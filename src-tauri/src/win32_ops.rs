use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::Path;
use std::process::Command;
use std::sync::Arc;
use std::thread;
use std::time::Duration;
use tauri::{AppHandle, Manager, WebviewWindow};

#[cfg(windows)]
use windows_sys::Win32::Foundation::{GlobalFree, HWND, POINT, RECT};
#[cfg(windows)]
use windows_sys::Win32::Graphics::Gdi::{
    BitBlt, CreateCompatibleBitmap, CreateCompatibleDC, DeleteDC, DeleteObject, GetDC, GetDIBits,
    ReleaseDC, SelectObject, BITMAPINFO, BITMAPINFOHEADER, BI_RGB, DIB_RGB_COLORS, SRCCOPY,
};
#[cfg(windows)]
use windows_sys::Win32::System::DataExchange::{
    CloseClipboard, EmptyClipboard, GetClipboardData, OpenClipboard, SetClipboardData,
};
#[cfg(windows)]
use windows_sys::Win32::System::Memory::{
    GlobalAlloc, GlobalLock, GlobalSize, GlobalUnlock, GMEM_MOVEABLE,
};
#[cfg(windows)]
use windows_sys::Win32::System::ProcessStatus::{K32GetProcessMemoryInfo, PROCESS_MEMORY_COUNTERS};
#[cfg(windows)]
use windows_sys::Win32::System::Threading::GetCurrentProcess;
#[cfg(windows)]
use windows_sys::Win32::UI::Input::KeyboardAndMouse::{RegisterHotKey, MOD_ALT, MOD_NOREPEAT};
#[cfg(windows)]
use windows_sys::Win32::UI::WindowsAndMessaging::{
    GetCursorPos, GetMessageW, GetWindowLongW, GetWindowRect, SetWindowLongW, SetWindowPos,
    ShowWindow, GWL_EXSTYLE, GWL_STYLE, HWND_NOTOPMOST, HWND_TOPMOST, MSG, SWP_FRAMECHANGED,
    SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOSIZE, SWP_NOZORDER, SW_HIDE, SW_SHOW, SW_SHOWNA, WM_HOTKEY,
};

#[cfg(windows)]
const CF_UNICODETEXT: u32 = 13;
#[cfg(windows)]
const CF_DIB: u32 = 8;
#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;
#[cfg(windows)]
const VK_Q: u32 = 0x51;

/// Bottom-to-top overlay stacking order matching actual Electron hierarchy:
/// main (10) < bg-tasks (20) < bubble (30) < dock (40) < chat (60) < soft-keyboard (70) < menu (80) < screenshot (100).
pub const OVERLAY_Z_ORDER: &[&str] = &[
    "main",
    "bg-tasks",
    "bubble",
    "dock",
    "chat",
    "soft-keyboard",
    "menu",
    "screenshot",
];

#[cfg(windows)]
pub fn get_hwnd(win: &WebviewWindow) -> Option<HWND> {
    win.hwnd().ok().map(|h| h.0 as HWND)
}

/// Permanently removes Win32 WS_CAPTION / WS_SYSMENU / WS_THICKFRAME / edge styles
/// that tao 0.38.0 leaves on frameless top-level windows (which causes Windows Aero/DWM
/// to paint a native blue-grey title bar when WS_EX_TRANSPARENT toggles).
#[cfg(windows)]
pub fn strip_native_frame(win: &WebviewWindow) {
    let Some(hwnd) = get_hwnd(win) else {
        return;
    };
    unsafe {
        let cur_style = GetWindowLongW(hwnd, GWL_STYLE) as u32;
        let strip_mask: u32 = 0x00CF_0000; // WS_CAPTION | WS_THICKFRAME | WS_SYSMENU | WS_MINIMIZEBOX | WS_MAXIMIZEBOX
        let next_style = (cur_style & !strip_mask) | 0x8000_0000; // WS_POPUP
        SetWindowLongW(hwnd, GWL_STYLE, next_style as i32);

        let cur_ex = GetWindowLongW(hwnd, GWL_EXSTYLE) as u32;
        let strip_ex: u32 = 0x0000_0301; // WS_EX_DLGMODALFRAME | WS_EX_WINDOWEDGE | WS_EX_CLIENTEDGE
        let next_ex = cur_ex & !strip_ex;
        SetWindowLongW(hwnd, GWL_EXSTYLE, next_ex as i32);

        SetWindowPos(
            hwnd,
            std::ptr::null_mut(),
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        );
    }
}

#[cfg(not(windows))]
pub fn strip_native_frame(_win: &WebviewWindow) {}

/// Directly flips WS_EX_TRANSPARENT on GWL_EXSTYLE (keeping WS_EX_LAYERED)
/// without going through tao::set_ignore_cursor_events, which would re-apply
/// WS_CAPTION | WS_SYSMENU via to_window_styles() and paint a native title bar.
#[cfg(windows)]
pub fn set_click_through(win: &WebviewWindow, ignore: bool) {
    let Some(hwnd) = get_hwnd(win) else {
        return;
    };
    unsafe {
        let cur_ex = GetWindowLongW(hwnd, GWL_EXSTYLE) as u32;
        let next_ex = if ignore {
            cur_ex | 0x0008_0000 | 0x0000_0020 // WS_EX_LAYERED | WS_EX_TRANSPARENT
        } else {
            (cur_ex | 0x0008_0000) & !0x0000_0020 // keep WS_EX_LAYERED, clear WS_EX_TRANSPARENT
        };
        if next_ex != cur_ex {
            SetWindowLongW(hwnd, GWL_EXSTYLE, next_ex as i32);
        }
    }
}

#[cfg(not(windows))]
pub fn set_click_through(_win: &WebviewWindow, _ignore: bool) {}

/// Directly updates HWND_TOPMOST / HWND_NOTOPMOST without calling tao's
/// set_window_flags() (which would restore WS_CAPTION | WS_SYSMENU).
#[cfg(windows)]
pub fn set_topmost(win: &WebviewWindow, topmost: bool) {
    let Some(hwnd) = get_hwnd(win) else {
        return;
    };
    unsafe {
        SetWindowPos(
            hwnd,
            if topmost { HWND_TOPMOST } else { HWND_NOTOPMOST },
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        );
    }
}

#[cfg(not(windows))]
pub fn set_topmost(_win: &WebviewWindow, _topmost: bool) {}

/// Pure Win32 show that strips WS_CAPTION/WS_SYSMENU first and calls ShowWindow
/// directly, bypassing tao::Window::show() which re-applies to_window_styles().
#[cfg(windows)]
pub fn show_frameless(win: &WebviewWindow, activate: bool) {
    strip_native_frame(win);
    if let Some(hwnd) = get_hwnd(win) {
        unsafe {
            ShowWindow(hwnd, if activate { SW_SHOW } else { SW_SHOWNA });
        }
    }
}

#[cfg(not(windows))]
pub fn show_frameless(win: &WebviewWindow, _activate: bool) {
    let _ = win.show();
}

/// Pure Win32 hide bypassing tao::Window::hide() so GWL_STYLE stays clean.
#[cfg(windows)]
pub fn hide_frameless(win: &WebviewWindow) {
    if let Some(hwnd) = get_hwnd(win) {
        unsafe {
            ShowWindow(hwnd, SW_HIDE);
        }
    }
}

#[cfg(not(windows))]
pub fn hide_frameless(win: &WebviewWindow) {
    let _ = win.hide();
}

#[cfg(windows)]
pub fn get_cursor_pos_phys() -> Option<(i32, i32)> {
    unsafe {
        let mut pt = POINT { x: 0, y: 0 };
        if GetCursorPos(&mut pt) != 0 {
            return Some((pt.x, pt.y));
        }
    }
    None
}

#[cfg(not(windows))]
pub fn get_cursor_pos_phys() -> Option<(i32, i32)> {
    None
}

#[cfg(windows)]
pub fn get_win_rect_phys(win: &WebviewWindow) -> Option<(i32, i32, i32, i32)> {
    let hwnd = get_hwnd(win)?;
    unsafe {
        let mut r = RECT {
            left: 0,
            top: 0,
            right: 0,
            bottom: 0,
        };
        if GetWindowRect(hwnd, &mut r) != 0 {
            return Some((r.left, r.top, r.right - r.left, r.bottom - r.top));
        }
    }
    None
}

#[cfg(windows)]
pub fn enforce_z_order(app: &AppHandle, always_on_top: bool, order: &[&str]) {
    let insert_after = if always_on_top {
        HWND_TOPMOST
    } else {
        HWND_NOTOPMOST
    };
    unsafe {
        for label in order {
            let Some(win) = app.get_webview_window(label) else {
                continue;
            };
            // Always update `main` when included; skip hidden overlay windows cleanly.
            if *label != "main" && !win.is_visible().unwrap_or(false) {
                continue;
            }
            let target_band = if matches!(*label, "menu" | "soft-keyboard" | "screenshot") {
                HWND_TOPMOST
            } else {
                insert_after
            };
            if let Some(hwnd) = get_hwnd(&win) {
                // Self-heal if tao::set_outer_position / set_inner_size re-applied WS_CAPTION
                let cur_style = GetWindowLongW(hwnd, GWL_STYLE) as u32;
                if (cur_style & 0x00CF_0000) != 0 {
                    strip_native_frame(&win);
                }
                SetWindowPos(
                    hwnd,
                    target_band,
                    0,
                    0,
                    0,
                    0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
                );
            }
        }
    }
}

#[cfg(not(windows))]
pub fn enforce_z_order(_app: &AppHandle, _always_on_top: bool, _order: &[&str]) {}

#[cfg(windows)]
pub fn current_process_rss_mb() -> f64 {
    unsafe {
        let mut pmc: PROCESS_MEMORY_COUNTERS = std::mem::zeroed();
        pmc.cb = std::mem::size_of::<PROCESS_MEMORY_COUNTERS>() as u32;
        if K32GetProcessMemoryInfo(GetCurrentProcess(), &mut pmc, pmc.cb) != 0 {
            return pmc.WorkingSetSize as f64 / (1024.0 * 1024.0);
        }
    }
    0.0
}

#[cfg(not(windows))]
pub fn current_process_rss_mb() -> f64 {
    0.0
}

pub fn base64_encode(input: &[u8]) -> String {
    const TABLE: &[u8; 64] =
        b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity((input.len() + 2) / 3 * 4);
    let mut i = 0;
    while i < input.len() {
        let b0 = input[i] as u32;
        let b1 = if i + 1 < input.len() {
            input[i + 1] as u32
        } else {
            0
        };
        let b2 = if i + 2 < input.len() {
            input[i + 2] as u32
        } else {
            0
        };
        let triple = (b0 << 16) | (b1 << 8) | b2;
        out.push(TABLE[((triple >> 18) & 0x3f) as usize] as char);
        out.push(TABLE[((triple >> 12) & 0x3f) as usize] as char);
        if i + 1 < input.len() {
            out.push(TABLE[((triple >> 6) & 0x3f) as usize] as char);
        } else {
            out.push('=');
        }
        if i + 2 < input.len() {
            out.push(TABLE[(triple & 0x3f) as usize] as char);
        } else {
            out.push('=');
        }
        i += 3;
    }
    out
}

#[cfg(windows)]
pub fn clipboard_write_text(text: &str) -> Result<(), String> {
    let utf16: Vec<u16> = text.encode_utf16().chain(std::iter::once(0)).collect();
    let bytes_len = utf16.len() * 2;
    unsafe {
        if OpenClipboard(std::ptr::null_mut()) == 0 {
            return Err("OpenClipboard failed".to_string());
        }
        EmptyClipboard();
        let hmem = GlobalAlloc(GMEM_MOVEABLE, bytes_len);
        if hmem.is_null() {
            CloseClipboard();
            return Err("GlobalAlloc failed".to_string());
        }
        let ptr = GlobalLock(hmem) as *mut u16;
        if ptr.is_null() {
            GlobalFree(hmem);
            CloseClipboard();
            return Err("GlobalLock failed".to_string());
        }
        std::ptr::copy_nonoverlapping(utf16.as_ptr(), ptr, utf16.len());
        GlobalUnlock(hmem);
        if SetClipboardData(CF_UNICODETEXT, hmem).is_null() {
            GlobalFree(hmem);
            CloseClipboard();
            return Err("SetClipboardData failed".to_string());
        }
        CloseClipboard();
    }
    Ok(())
}

#[cfg(not(windows))]
pub fn clipboard_write_text(_text: &str) -> Result<(), String> {
    Err("clipboard unsupported on this platform".to_string())
}

#[cfg(windows)]
pub fn clipboard_read_text() -> String {
    unsafe {
        if OpenClipboard(std::ptr::null_mut()) == 0 {
            return String::new();
        }
        let hmem = GetClipboardData(CF_UNICODETEXT);
        if hmem.is_null() {
            CloseClipboard();
            return String::new();
        }
        let ptr = GlobalLock(hmem) as *const u16;
        if ptr.is_null() {
            CloseClipboard();
            return String::new();
        }
        let max_u16 = GlobalSize(hmem) / 2;
        let slice = std::slice::from_raw_parts(ptr, max_u16);
        let len = slice.iter().position(|&c| c == 0).unwrap_or(slice.len());
        let text = String::from_utf16_lossy(&slice[..len]);
        GlobalUnlock(hmem);
        CloseClipboard();
        text
    }
}

#[cfg(not(windows))]
pub fn clipboard_read_text() -> String {
    String::new()
}

#[cfg(windows)]
pub fn clipboard_read_image_data_url() -> String {
    unsafe {
        if OpenClipboard(std::ptr::null_mut()) == 0 {
            return String::new();
        }
        let hmem = GetClipboardData(CF_DIB);
        if hmem.is_null() {
            CloseClipboard();
            return String::new();
        }
        let size = GlobalSize(hmem);
        if size < 40 {
            CloseClipboard();
            return String::new();
        }
        let ptr = GlobalLock(hmem) as *const u8;
        if ptr.is_null() {
            CloseClipboard();
            return String::new();
        }
        let dib = std::slice::from_raw_parts(ptr, size);
        let header_size = u32::from_le_bytes([dib[0], dib[1], dib[2], dib[3]]) as usize;
        let bit_count = u16::from_le_bytes([dib[14], dib[15]]) as usize;
        let clr_used = if dib.len() >= 36 {
            u32::from_le_bytes([dib[32], dib[33], dib[34], dib[35]]) as usize
        } else {
            0
        };
        let palette_bytes = if clr_used > 0 {
            clr_used * 4
        } else if bit_count <= 8 {
            (1usize << bit_count) * 4
        } else {
            0
        };
        let pixel_offset = (14 + header_size + palette_bytes) as u32;
        let total_size = (14 + dib.len()) as u32;
        let mut bmp = Vec::with_capacity(total_size as usize);
        bmp.extend_from_slice(b"BM");
        bmp.extend_from_slice(&total_size.to_le_bytes());
        bmp.extend_from_slice(&0u32.to_le_bytes());
        bmp.extend_from_slice(&pixel_offset.to_le_bytes());
        bmp.extend_from_slice(dib);
        GlobalUnlock(hmem);
        CloseClipboard();
        format!("data:image/bmp;base64,{}", base64_encode(&bmp))
    }
}

#[cfg(not(windows))]
pub fn clipboard_read_image_data_url() -> String {
    String::new()
}

/// Pure Win32 GDI fallback screen capture returning a BMP data URL (rendered natively by WebView2).
#[cfg(windows)]
pub fn capture_screen_bmp_data_url(x: i32, y: i32, w: i32, h: i32) -> Option<String> {
    if w <= 0 || h <= 0 {
        return None;
    }
    unsafe {
        let hdc_screen = GetDC(std::ptr::null_mut());
        if hdc_screen.is_null() {
            return None;
        }
        let hdc_mem = CreateCompatibleDC(hdc_screen);
        if hdc_mem.is_null() {
            ReleaseDC(std::ptr::null_mut(), hdc_screen);
            return None;
        }
        let hbm = CreateCompatibleBitmap(hdc_screen, w, h);
        if hbm.is_null() {
            DeleteDC(hdc_mem);
            ReleaseDC(std::ptr::null_mut(), hdc_screen);
            return None;
        }
        let old_obj = SelectObject(hdc_mem, hbm as _);
        let blt_ok = BitBlt(hdc_mem, 0, 0, w, h, hdc_screen, x, y, SRCCOPY) != 0;

        let mut bi = BITMAPINFO {
            bmiHeader: BITMAPINFOHEADER {
                biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
                biWidth: w,
                biHeight: -h, // top-down DIB
                biPlanes: 1,
                biBitCount: 32,
                biCompression: BI_RGB,
                biSizeImage: 0,
                biXPelsPerMeter: 0,
                biYPelsPerMeter: 0,
                biClrUsed: 0,
                biClrImportant: 0,
            },
            bmiColors: [std::mem::zeroed(); 1],
        };

        let row_bytes = (w as usize) * 4;
        let pixel_bytes = row_bytes * (h as usize);
        let mut pixels = vec![0u8; pixel_bytes];
        let lines = if blt_ok {
            GetDIBits(
                hdc_mem,
                hbm,
                0,
                h as u32,
                pixels.as_mut_ptr() as _,
                &mut bi,
                DIB_RGB_COLORS,
            )
        } else {
            0
        };

        SelectObject(hdc_mem, old_obj);
        DeleteObject(hbm as _);
        DeleteDC(hdc_mem);
        ReleaseDC(std::ptr::null_mut(), hdc_screen);

        if lines == 0 {
            return None;
        }

        let header_len = 40u32;
        let pixel_offset = 14 + header_len;
        let total_size = pixel_offset + (pixel_bytes as u32);
        let mut bmp = Vec::with_capacity(total_size as usize);
        bmp.extend_from_slice(b"BM");
        bmp.extend_from_slice(&total_size.to_le_bytes());
        bmp.extend_from_slice(&0u32.to_le_bytes());
        bmp.extend_from_slice(&pixel_offset.to_le_bytes());
        bmp.extend_from_slice(&header_len.to_le_bytes());
        bmp.extend_from_slice(&w.to_le_bytes());
        bmp.extend_from_slice(&(-h).to_le_bytes());
        bmp.extend_from_slice(&1u16.to_le_bytes());
        bmp.extend_from_slice(&32u16.to_le_bytes());
        bmp.extend_from_slice(&0u32.to_le_bytes());
        bmp.extend_from_slice(&(pixel_bytes as u32).to_le_bytes());
        bmp.extend_from_slice(&[0u8; 16]);
        bmp.extend_from_slice(&pixels);
        Some(format!("data:image/bmp;base64,{}", base64_encode(&bmp)))
    }
}

#[cfg(not(windows))]
pub fn capture_screen_bmp_data_url(_x: i32, _y: i32, _w: i32, _h: i32) -> Option<String> {
    None
}

pub fn open_folder(path: &Path) -> Result<(), String> {
    let _ = std::fs::create_dir_all(path);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        Command::new("explorer.exe")
            .arg(path)
            .creation_flags(CREATE_NO_WINDOW)
            .spawn()
            .map_err(|e| e.to_string())?;
        return Ok(());
    }
    #[cfg(not(windows))]
    {
        let _ = path;
        Err("open_folder unsupported".to_string())
    }
}

fn decode_chunked_body(raw: &[u8]) -> Vec<u8> {
    let mut out = Vec::new();
    let mut idx = 0usize;
    while idx < raw.len() {
        let Some(rel_end) = raw[idx..].windows(2).position(|w| w == b"\r\n") else {
            break;
        };
        let size_line = std::str::from_utf8(&raw[idx..idx + rel_end]).unwrap_or("");
        let hex = size_line.split(';').next().unwrap_or("").trim();
        let Ok(chunk_len) = usize::from_str_radix(hex, 16) else {
            break;
        };
        idx += rel_end + 2;
        if chunk_len == 0 || idx + chunk_len > raw.len() {
            break;
        }
        out.extend_from_slice(&raw[idx..idx + chunk_len]);
        idx += chunk_len + 2;
    }
    out
}

/// Minimal dependency-free HTTP/1.1 POST JSON helper for local loopback backend (`127.0.0.1:8765`).
pub fn http_post_json(
    addr_str: &str,
    path: &str,
    body: &str,
    timeout_ms: u64,
) -> Result<(u16, String), String> {
    let addr: SocketAddr = addr_str.parse().map_err(|e| format!("bad addr: {e}"))?;
    let timeout = Duration::from_millis(timeout_ms.max(200));
    let mut stream =
        TcpStream::connect_timeout(&addr, timeout).map_err(|e| format!("connect failed: {e}"))?;
    let _ = stream.set_read_timeout(Some(timeout));
    let _ = stream.set_write_timeout(Some(timeout));

    let req = format!(
        "POST {path} HTTP/1.1\r\nHost: {addr_str}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
        body.len()
    );
    stream
        .write_all(req.as_bytes())
        .map_err(|e| format!("write failed: {e}"))?;

    let mut resp = Vec::new();
    let _ = stream.read_to_end(&mut resp);
    let Some(hdr_end) = resp.windows(4).position(|w| w == b"\r\n\r\n") else {
        return Err("invalid HTTP response".to_string());
    };
    let headers = String::from_utf8_lossy(&resp[..hdr_end]);
    let status = headers
        .lines()
        .next()
        .and_then(|l| l.split_whitespace().nth(1))
        .and_then(|c| c.parse::<u16>().ok())
        .unwrap_or(0);
    let body_raw = &resp[hdr_end + 4..];
    let is_chunked = headers
        .lines()
        .any(|l| l.to_ascii_lowercase().contains("transfer-encoding: chunked"));
    let body_bytes = if is_chunked {
        decode_chunked_body(body_raw)
    } else {
        body_raw.to_vec()
    };
    Ok((status, String::from_utf8_lossy(&body_bytes).to_string()))
}

/// Minimal dependency-free HTTP/1.1 GET helper for local loopback backend (`127.0.0.1:8765`).
pub fn http_get(addr_str: &str, path: &str, timeout_ms: u64) -> Result<(u16, String), String> {
    let addr: SocketAddr = addr_str.parse().map_err(|e| format!("bad addr: {e}"))?;
    let timeout = Duration::from_millis(timeout_ms.max(200));
    let mut stream =
        TcpStream::connect_timeout(&addr, timeout).map_err(|e| format!("connect failed: {e}"))?;
    let _ = stream.set_read_timeout(Some(timeout));
    let _ = stream.set_write_timeout(Some(timeout));

    let req = format!(
        "GET {path} HTTP/1.1\r\nHost: {addr_str}\r\nConnection: close\r\n\r\n"
    );
    stream
        .write_all(req.as_bytes())
        .map_err(|e| format!("write failed: {e}"))?;

    let mut resp = Vec::new();
    let _ = stream.read_to_end(&mut resp);
    let Some(hdr_end) = resp.windows(4).position(|w| w == b"\r\n\r\n") else {
        return Err("invalid HTTP response".to_string());
    };
    let headers = String::from_utf8_lossy(&resp[..hdr_end]);
    let status = headers
        .lines()
        .next()
        .and_then(|l| l.split_whitespace().nth(1))
        .and_then(|c| c.parse::<u16>().ok())
        .unwrap_or(0);
    let body_raw = &resp[hdr_end + 4..];
    let is_chunked = headers
        .lines()
        .any(|l| l.to_ascii_lowercase().contains("transfer-encoding: chunked"));
    let body_bytes = if is_chunked {
        decode_chunked_body(body_raw)
    } else {
        body_raw.to_vec()
    };
    Ok((status, String::from_utf8_lossy(&body_bytes).to_string()))
}

fn ps_quote(s: &str) -> String {
    format!("'{}'", s.replace('\'', "''"))
}

#[cfg(windows)]
pub fn pick_open_files_dialog(title: &str, filter: &str, multi: bool) -> Vec<String> {
    use std::os::windows::process::CommandExt;
    let script = format!(
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; \
         Add-Type -AssemblyName System.Windows.Forms; \
         $d = New-Object System.Windows.Forms.OpenFileDialog; \
         $d.Title = {title}; $d.Filter = {filter}; $d.Multiselect = ${multi}; \
         if ($d.ShowDialog() -eq 'OK') {{ $d.FileNames | ForEach-Object {{ Write-Output $_ }} }}",
        title = ps_quote(title),
        filter = ps_quote(filter),
        multi = if multi { "true" } else { "false" }
    );
    let Ok(out) = Command::new("powershell.exe")
        .args(["-NoProfile", "-STA", "-Command", &script])
        .creation_flags(CREATE_NO_WINDOW)
        .output()
    else {
        return Vec::new();
    };
    if !out.status.success() {
        return Vec::new();
    }
    String::from_utf8_lossy(&out.stdout)
        .lines()
        .map(|l| l.trim().to_string())
        .filter(|l| !l.is_empty())
        .collect()
}

#[cfg(not(windows))]
pub fn pick_open_files_dialog(_title: &str, _filter: &str, _multi: bool) -> Vec<String> {
    Vec::new()
}

#[cfg(windows)]
pub fn pick_save_file_dialog(title: &str, default_name: &str, filter: &str) -> Option<String> {
    use std::os::windows::process::CommandExt;
    let script = format!(
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; \
         Add-Type -AssemblyName System.Windows.Forms; \
         $d = New-Object System.Windows.Forms.SaveFileDialog; \
         $d.Title = {title}; $d.FileName = {default_name}; $d.Filter = {filter}; \
         if ($d.ShowDialog() -eq 'OK') {{ Write-Output $d.FileName }}",
        title = ps_quote(title),
        default_name = ps_quote(default_name),
        filter = ps_quote(filter),
    );
    let out = Command::new("powershell.exe")
        .args(["-NoProfile", "-STA", "-Command", &script])
        .creation_flags(CREATE_NO_WINDOW)
        .output()
        .ok()?;
    if !out.status.success() {
        return None;
    }
    let path = String::from_utf8_lossy(&out.stdout).trim().to_string();
    if path.is_empty() {
        None
    } else {
        Some(path)
    }
}

#[cfg(not(windows))]
pub fn pick_save_file_dialog(_title: &str, _default_name: &str, _filter: &str) -> Option<String> {
    None
}

/// Spawns a dedicated Win32 hotkey thread listening for global Alt+Q without extra crates.
#[cfg(windows)]
pub fn spawn_alt_q_hotkey(on_trigger: Arc<dyn Fn() + Send + Sync>) {
    thread::spawn(move || unsafe {
        if RegisterHotKey(std::ptr::null_mut(), 1, MOD_ALT | MOD_NOREPEAT, VK_Q) == 0 {
            return;
        }
        let mut msg: MSG = std::mem::zeroed();
        while GetMessageW(&mut msg, std::ptr::null_mut(), 0, 0) > 0 {
            if msg.message == WM_HOTKEY && msg.wParam == 1 {
                on_trigger();
            }
        }
    });
}

#[cfg(not(windows))]
pub fn spawn_alt_q_hotkey(_on_trigger: Arc<dyn Fn() + Send + Sync>) {}
