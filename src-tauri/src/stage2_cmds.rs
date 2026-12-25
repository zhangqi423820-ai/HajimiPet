use crate::win32_ops::{
    capture_screen_bmp_data_url, clipboard_read_image_data_url, clipboard_read_text,
    clipboard_write_text, enforce_z_order, get_cursor_pos_phys, get_hwnd, hide_frameless,
    http_get, http_post_json, open_folder, pick_open_files_dialog, pick_save_file_dialog,
    set_click_through, set_topmost, show_frameless, strip_native_frame, OVERLAY_Z_ORDER,
};
use crate::{
    apply_scale, broadcast_settings, clamp_logical_pos, get_bottom_right_logical,
    get_dynamic_canvas_size, hide_dock_internal, save_stage1_prefs, DragOrigin, SharedState,
};
use serde_json::{json, Value};
use std::fs;
use std::path::PathBuf;
use std::sync::mpsc;
use std::thread;
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use tauri::webview::PageLoadEvent;
use tauri::{
    AppHandle, Emitter, LogicalPosition, LogicalSize, Manager, PhysicalPosition, Position, Size,
    WebviewUrl, WebviewWindow, WebviewWindowBuilder, WindowEvent,
};

const BACKEND_ADDR: &str = "127.0.0.1:8765";

const BUBBLE_W: f64 = 320.0;
const BUBBLE_H: f64 = 290.0;
const BG_TASKS_W: f64 = 176.0;
const BG_TASKS_H: f64 = 240.0;
const CHAT_W: f64 = 404.0;
const CHAT_H: f64 = 158.0;
const CHAT_DRAWER_EXTRA_H: f64 = 284.0;
const CHAT_PHONE_H: f64 = 500.0;
const SOFT_KB_W: f64 = 424.0;
const SOFT_KB_H: f64 = 266.0;
const MENU_W: f64 = 308.0;
const MENU_H: f64 = 655.0;

#[derive(Debug, Clone)]
pub struct CharRect {
    pub x: f64,
    pub y: f64,
    pub width: f64,
    pub height: f64,
    pub head_top: Option<f64>,
    pub band_left: Option<f64>,
    pub band_right: Option<f64>,
}

fn unix_ms() -> u128 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis()
}

fn get_ui_scale(state: &SharedState) -> f64 {
    state
        .lock()
        .ok()
        .and_then(|st| st.prefs.get("scale").and_then(|v| v.as_f64()))
        .unwrap_or(1.0)
        .clamp(0.5, 1.5)
}

fn get_aot(state: &SharedState) -> bool {
    state
        .lock()
        .ok()
        .and_then(|st| st.prefs.get("alwaysOnTop").and_then(|v| v.as_bool()))
        .unwrap_or(true)
}

fn get_mode(state: &SharedState) -> String {
    state
        .lock()
        .ok()
        .and_then(|st| st.prefs.get("mode").and_then(|v| v.as_str()).map(String::from))
        .unwrap_or_else(|| "full".to_string())
}

fn get_work_area_logical(app: &AppHandle) -> (f64, f64, f64, f64, f64) {
    if let Ok(Some(mon)) = app.primary_monitor() {
        let sf = mon.scale_factor();
        let wa = mon.work_area();
        return (
            wa.position.x as f64 / sf,
            wa.position.y as f64 / sf,
            wa.size.width as f64 / sf,
            wa.size.height as f64 / sf,
            sf,
        );
    }
    (0.0, 0.0, 1920.0, 1040.0, 1.0)
}

fn get_monitor_bounds_logical(app: &AppHandle, px: i32, py: i32) -> (f64, f64, f64, f64, f64) {
    if let Ok(monitors) = app.available_monitors() {
        for mon in monitors {
            let pos = mon.position();
            let sz = mon.size();
            if px >= pos.x
                && px < pos.x + sz.width as i32
                && py >= pos.y
                && py < pos.y + sz.height as i32
            {
                let sf = mon.scale_factor();
                return (
                    pos.x as f64 / sf,
                    pos.y as f64 / sf,
                    sz.width as f64 / sf,
                    sz.height as f64 / sf,
                    sf,
                );
            }
        }
    }
    if let Ok(Some(mon)) = app.primary_monitor() {
        let sf = mon.scale_factor();
        let pos = mon.position();
        let sz = mon.size();
        return (
            pos.x as f64 / sf,
            pos.y as f64 / sf,
            sz.width as f64 / sf,
            sz.height as f64 / sf,
            sf,
        );
    }
    (0.0, 0.0, 1920.0, 1080.0, 1.0)
}

fn get_char_screen_rect(app: &AppHandle, state: &SharedState) -> Option<CharRect> {
    let main_win = app.get_webview_window("main")?;
    let sf = main_win.scale_factor().unwrap_or(1.0);
    let op = main_win
        .outer_position()
        .unwrap_or(PhysicalPosition { x: 0, y: 0 });
    let mx = op.x as f64 / sf;
    let my = op.y as f64 / sf;
    let (lw, lh, reported) = state
        .lock()
        .ok()
        .map(|st| (st.locked_w, st.locked_h, st.char_rect.clone()))
        .unwrap_or((480.0, 642.0, None));

    if let Some(r) = reported {
        if r.width > 10.0 && r.height > 10.0 {
            return Some(CharRect {
                x: mx + r.x,
                y: my + r.y,
                width: r.width,
                height: r.height,
                head_top: r.head_top.map(|v| my + v),
                band_left: r.band_left.map(|v| mx + v),
                band_right: r.band_right.map(|v| mx + v),
            });
        }
    }
    Some(CharRect {
        x: mx + lw * 0.14,
        y: my + lh * 0.12,
        width: lw * 0.72,
        height: lh * 0.82,
        head_top: Some(my + lh * 0.12),
        band_left: Some(mx + lw * 0.14),
        band_right: Some(mx + lw * 0.86),
    })
}

fn emit_to_lazy(app: &AppHandle, state: &SharedState, label: &str, event: &str, payload: Value) {
    let should_queue = state
        .lock()
        .ok()
        .map(|st| !st.lazy_ready.contains(label))
        .unwrap_or(false);
    if should_queue {
        if let Ok(mut st) = state.lock() {
            let list = st
                .pending_lazy_emits
                .entry(label.to_string())
                .or_default();
            if let Some(pos) = list.iter().position(|(ev, _)| ev == event) {
                list[pos].1 = payload.clone();
            } else {
                list.push((event.to_string(), payload.clone()));
            }
        }
    }
    let _ = app.emit_to(label, event, payload);
}

fn build_lazy_window(
    app: &AppHandle,
    label: &str,
    url_path: &str,
    title: &str,
    width: f64,
    height: f64,
    transparent: bool,
    resizable: bool,
    focusable: bool,
    always_on_top: bool,
    skip_taskbar: bool,
    min_size: Option<(f64, f64)>,
) -> Option<WebviewWindow> {
    if let Some(existing) = app.get_webview_window(label) {
        return Some(existing);
    }
    let state_for_load = app.state::<SharedState>().inner().clone();
    let label_for_load = label.to_string();
    let app_for_load = app.clone();

    let mut builder = WebviewWindowBuilder::new(app, label, WebviewUrl::App(url_path.into()))
        .title(title)
        .inner_size(width, height)
        .decorations(false)
        .transparent(transparent)
        .shadow(false)
        .resizable(resizable)
        .maximizable(false)
        .minimizable(false)
        .focused(false)
        .focusable(focusable)
        .always_on_top(always_on_top)
        .skip_taskbar(skip_taskbar)
        .visible(false)
        .on_page_load(move |_w, ev| {
            if matches!(ev.event(), PageLoadEvent::Finished) {
                let st_c = state_for_load.clone();
                let lbl_c = label_for_load.clone();
                let app_c = app_for_load.clone();
                thread::spawn(move || {
                    // Brief settle so DOMContentLoaded + async tauri.event.listen() resolve
                    thread::sleep(Duration::from_millis(80));
                    let queued = if let Ok(mut st) = st_c.lock() {
                        st.lazy_ready.insert(lbl_c.clone());
                        st.pending_lazy_emits.remove(&lbl_c).unwrap_or_default()
                    } else {
                        Vec::new()
                    };
                    for (event_name, payload) in queued {
                        let _ = app_c.emit_to(&lbl_c, &event_name, payload);
                    }
                });
            }
        });

    if let Some((mw, mh)) = min_size {
        builder = builder.min_inner_size(mw, mh);
    }

    let win = match builder.build() {
        Ok(w) => w,
        Err(e) => {
            if let Ok(st) = app.state::<SharedState>().lock() {
                crate::append_line(
                    &st.log_path,
                    &format!("[ERROR] build_lazy_window({label}) failed: {e}"),
                );
            }
            return None;
        }
    };
    strip_native_frame(&win);
    let state_for_ev = app.state::<SharedState>().inner().clone();
    let label_for_ev = label.to_string();
    let win_clone = win.clone();
    win.on_window_event(move |ev| match ev {
        WindowEvent::Focused(false) if label_for_ev == "menu" => {
            hide_frameless(&win_clone);
        }
        WindowEvent::Destroyed => {
            if let Ok(mut st) = state_for_ev.lock() {
                st.lazy_ready.remove(&label_for_ev);
                st.pending_lazy_emits.remove(&label_for_ev);
            }
        }
        _ => {}
    });
    Some(win)
}

fn merge_prefs_patch(state: &SharedState, key: &str, patch: &Value) -> Value {
    let mut st = match state.lock() {
        Ok(g) => g,
        Err(_) => return json!({}),
    };
    if let Some(obj) = st.prefs.as_object_mut() {
        if let Some(patch_obj) = patch.as_object() {
            let entry = obj.entry(key.to_string()).or_insert_with(|| json!({}));
            if let Some(entry_obj) = entry.as_object_mut() {
                for (k, v) in patch_obj {
                    entry_obj.insert(k.clone(), v.clone());
                }
            } else {
                *entry = patch.clone();
            }
        }
        save_stage1_prefs(&st.stage1_prefs_path, &st.prefs);
    }
    st.prefs.clone()
}

fn get_pref_pinned(state: &SharedState, key: &str) -> bool {
    state
        .lock()
        .ok()
        .and_then(|st| {
            st.prefs
                .get(key)
                .and_then(|o| o.get("pinned"))
                .and_then(|v| v.as_bool())
        })
        .unwrap_or(true)
}

fn set_pref_pinned(app: &AppHandle, state: &SharedState, label: &str, key: &str, pinned: bool) {
    let prefs = merge_prefs_patch(state, key, &json!({ "pinned": pinned }));
    if let Some(w) = app.get_webview_window(label) {
        set_topmost(&w, pinned);
    }
    broadcast_settings(app, &prefs);
}

fn emit_bubble_visibility(app: &AppHandle, visible: bool, dock: &str) {
    if !visible {
        let _ = app.emit_to(
            "main",
            "bubble-visibility",
            json!({ "visible": false, "dock": "", "rect": Value::Null }),
        );
        return;
    }
    let rect = match (app.get_webview_window("main"), app.get_webview_window("bubble")) {
        (Some(mw), Some(bw)) => {
            let sf = mw.scale_factor().unwrap_or(1.0);
            let mp = mw
                .outer_position()
                .unwrap_or(PhysicalPosition { x: 0, y: 0 });
            let bp = bw
                .outer_position()
                .unwrap_or(PhysicalPosition { x: 0, y: 0 });
            let bs = bw.outer_size().unwrap_or_default();
            let left = (bp.x - mp.x) as f64 / sf;
            let top = (bp.y - mp.y) as f64 / sf;
            let width = bs.width as f64 / sf;
            let height = bs.height as f64 / sf;
            json!({
                "left": left,
                "top": top,
                "right": left + width,
                "bottom": top + height,
                "width": width,
                "height": height
            })
        }
        _ => Value::Null,
    };
    let _ = app.emit_to(
        "main",
        "bubble-visibility",
        json!({ "visible": true, "dock": dock, "rect": rect }),
    );
}

fn position_bubble_window(app: &AppHandle, state: &SharedState) {
    let Some(win) = app.get_webview_window("bubble") else {
        return;
    };
    let Some(cr) = get_char_screen_rect(app, state) else {
        return;
    };
    let (wa_x, wa_y, wa_w, wa_h, _) = get_work_area_logical(app);
    let s = get_ui_scale(state);
    let is_chibi = get_mode(state) == "chibi";
    let bw = (BUBBLE_W * s).round();
    let bh = (BUBBLE_H * s).round();
    let top_y = cr.head_top.unwrap_or(cr.y);

    let mut dock = "above";
    let mut x = (cr.x + (cr.width - bw) / 2.0).round();
    let mut y = (top_y - bh + 2.0).round();
    if y < wa_y + 4.0 {
        let space_left = cr.x - wa_x;
        let space_right = wa_x + wa_w - (cr.x + cr.width);
        let hug = (cr.width * if is_chibi { 0.06 } else { 0.12 }).round();
        let head_cy = top_y + cr.height * if is_chibi { 0.26 } else { 0.13 };
        if space_left >= space_right {
            dock = "left";
            x = (cr.x - bw + hug).round();
        } else {
            dock = "right";
            x = (cr.x + cr.width - hug).round();
        }
        y = (head_cy - bh / 2.0).round();
    }
    x = x.clamp(wa_x + 6.0, (wa_x + wa_w - bw - 6.0).max(wa_x + 6.0));
    y = y.clamp(wa_y + 6.0, (wa_y + wa_h - bh - 6.0).max(wa_y + 6.0));

    let _ = win.set_size(Size::Logical(LogicalSize::new(bw, bh)));
    let _ = win.set_position(Position::Logical(LogicalPosition::new(x, y)));
    emit_to_lazy(app, state, "bubble", "bubble-dock", json!(dock));
    enforce_z_order(app, get_aot(state), &OVERLAY_Z_ORDER[1..]);
    emit_bubble_visibility(app, true, dock);
}

pub fn hide_bubble_internal(app: &AppHandle, state: &SharedState) {
    if let Ok(mut st) = state.lock() {
        st.bubble_hide_seq = st.bubble_hide_seq.wrapping_add(1);
        st.bubble_hovering = false;
        st.bubble_ignore_mouse = true;
    }
    if let Some(win) = app.get_webview_window("bubble") {
        set_click_through(&win, true);
        let _ = app.emit_to("bubble", "bubble-update", json!({ "resetInteractive": true }));
        hide_frameless(&win);
    }
    emit_bubble_visibility(app, false, "");
}

pub fn show_bubble_internal(
    app: &AppHandle,
    state: &SharedState,
    text: String,
    auto_hide_ms: u64,
    options: Value,
) {
    let has_media = options
        .get("images")
        .and_then(|v| v.as_array())
        .map(|a| !a.is_empty())
        .unwrap_or(false)
        || options
            .get("audios")
            .and_then(|v| v.as_array())
            .map(|a| !a.is_empty())
            .unwrap_or(false);
    if text.trim().is_empty() && !has_media {
        hide_bubble_internal(app, state);
        return;
    }

    let aot = get_aot(state);
    let Some(win) = build_lazy_window(
        app,
        "bubble",
        "frontend/src/bubble.html",
        "哈基米气泡",
        BUBBLE_W,
        BUBBLE_H,
        true,
        false,
        false,
        aot,
        true,
        None,
    ) else {
        return;
    };
    let seq = {
        let mut st = match state.lock() {
            Ok(g) => g,
            Err(_) => return,
        };
        st.bubble_hide_seq = st.bubble_hide_seq.wrapping_add(1);
        st.bubble_ignore_mouse = true;
        st.bubble_hide_seq
    };
    set_topmost(&win, aot);
    set_click_through(&win, true);
    position_bubble_window(app, state);
    show_frameless(&win, false);
    enforce_z_order(app, aot, &OVERLAY_Z_ORDER[1..]);
    if let Ok(st) = state.lock() {
        let prefs_c = st.prefs.clone();
        drop(st);
        emit_to_lazy(app, state, "bubble", "settings-updated", prefs_c);
    }
    let mut payload = match options {
        Value::Object(map) => Value::Object(map),
        _ => json!({}),
    };
    if let Some(obj) = payload.as_object_mut() {
        obj.insert("text".to_string(), json!(text));
    }
    emit_to_lazy(app, state, "bubble", "bubble-update", payload);

    if auto_hide_ms > 0 {
        let app_c = app.clone();
        let state_c = state.clone();
        thread::spawn(move || {
            thread::sleep(Duration::from_millis(auto_hide_ms));
            let should_hide = state_c
                .lock()
                .ok()
                .map(|st| st.bubble_hide_seq == seq && !st.bubble_hovering)
                .unwrap_or(false);
            if should_hide {
                hide_bubble_internal(&app_c, &state_c);
            }
        });
    }
}

fn position_bg_tasks_window(app: &AppHandle, state: &SharedState) -> String {
    let Some(win) = app.get_webview_window("bg-tasks") else {
        return "right".to_string();
    };
    let Some(cr) = get_char_screen_rect(app, state) else {
        return "right".to_string();
    };
    let (wa_x, wa_y, wa_w, wa_h, _) = get_work_area_logical(app);
    let s = get_ui_scale(state);
    let is_chibi = get_mode(state) == "chibi";
    let bw = (BG_TASKS_W * s).round();
    let bh = (BG_TASKS_H * s).round();
    let gap = (9.0 * s).round();
    let right_edge = cr.band_right.unwrap_or(cr.x + cr.width);
    let left_edge = cr.band_left.unwrap_or(cr.x);
    let mut side = "right".to_string();
    let mut x = (right_edge + gap).round();
    if x + bw > wa_x + wa_w - 6.0 {
        let left_x = (left_edge - bw - gap).round();
        if left_x >= wa_x + 4.0 {
            side = "left".to_string();
            x = left_x;
        } else {
            x = (wa_x + wa_w - bw - 6.0).max(wa_x + 4.0);
        }
    }
    let y = (cr.y + cr.height * if is_chibi { 0.34 } else { 0.28 })
        .round()
        .clamp(wa_y + 8.0, (wa_y + wa_h - bh - 8.0).max(wa_y + 8.0));
    let _ = win.set_size(Size::Logical(LogicalSize::new(bw, bh)));
    let _ = win.set_position(Position::Logical(LogicalPosition::new(x, y)));
    enforce_z_order(app, get_aot(state), &OVERLAY_Z_ORDER[1..]);
    side
}

fn position_chat_window(app: &AppHandle, state: &SharedState) {
    let Some(win) = app.get_webview_window("chat") else {
        return;
    };
    let Some(cr) = get_char_screen_rect(app, state) else {
        return;
    };
    let (wa_x, wa_y, wa_w, wa_h, _) = get_work_area_logical(app);
    let s = get_ui_scale(state);
    let (is_phone, drawer_open, extra_h, aot) = state
        .lock()
        .ok()
        .map(|st| {
            let phone = st
                .prefs
                .get("chatMode")
                .and_then(|v| v.as_str())
                .map(|m| m == "phone")
                .unwrap_or(false);
            let a = st
                .prefs
                .get("alwaysOnTop")
                .and_then(|v| v.as_bool())
                .unwrap_or(true);
            (phone, st.chat_drawer_open, st.chat_extra_height, a)
        })
        .unwrap_or((false, false, 0.0, true));

    let extra = extra_h.clamp(0.0, 300.0).round();
    let raw_h = if is_phone {
        CHAT_PHONE_H
    } else if drawer_open {
        CHAT_H + CHAT_DRAWER_EXTRA_H
    } else {
        CHAT_H
    } + extra;
    let cw = (CHAT_W * s).round();
    let base_h = ((CHAT_H + extra) * s).round();
    let ch = (raw_h * s).round();
    let gap = (10.0 * s).round();

    let (mut x, mut y) = if is_phone {
        let space_left = cr.x - wa_x;
        let space_right = wa_x + wa_w - (cr.x + cr.width);
        let px = if space_left >= space_right {
            (cr.x - cw - gap).round()
        } else {
            (cr.x + cr.width + gap).round()
        };
        (px, (cr.y + cr.height - ch).round())
    } else {
        let mut px = (cr.x + (cr.width - cw) / 2.0).round();
        let mut bottom_y = (cr.y + cr.height + (6.0 * s).round() + base_h).round();
        if bottom_y > wa_y + wa_h - 6.0 {
            let space_left = cr.x - wa_x;
            let space_right = wa_x + wa_w - (cr.x + cr.width);
            px = if space_left >= space_right {
                (cr.x - cw - gap).round()
            } else {
                (cr.x + cr.width + gap).round()
            };
            bottom_y = (cr.y + cr.height - 12.0).round();
        }
        (px, bottom_y - ch)
    };
    x = x.clamp(wa_x + 8.0, (wa_x + wa_w - cw - 8.0).max(wa_x + 8.0));
    y = y.clamp(wa_y + 8.0, (wa_y + wa_h - ch - 8.0).max(wa_y + 8.0));

    let _ = win.set_size(Size::Logical(LogicalSize::new(cw, ch)));
    let _ = win.set_position(Position::Logical(LogicalPosition::new(x, y)));
    set_topmost(&win, aot);
    enforce_z_order(app, aot, &OVERLAY_Z_ORDER[1..]);
}

pub fn toggle_chat_internal(app: &AppHandle, state: &SharedState, force_state: Option<bool>) {
    let currently_visible = app
        .get_webview_window("chat")
        .and_then(|w| w.is_visible().ok())
        .unwrap_or(false);
    let target_open = force_state.unwrap_or(!currently_visible);

    if !target_open {
        if let Some(w) = app.get_webview_window("chat") {
            hide_frameless(&w);
        }
        if let Some(kb) = app.get_webview_window("soft-keyboard") {
            hide_frameless(&kb);
        }
        let _ = app.emit_to("main", "chat-window-state", false);
        let _ = app.emit_to("chat", "soft-keyboard-state", false);
        return;
    }

    let aot = get_aot(state);
    let Some(win) = build_lazy_window(
        app,
        "chat",
        "frontend/src/chat.html",
        "哈基米快捷聊天",
        CHAT_W,
        CHAT_H,
        true,
        false,
        true,
        aot,
        true,
        None,
    ) else {
        return;
    };
    position_chat_window(app, state);
    show_frameless(&win, true);
    let _ = win.set_focus();
    let (ws_online, prefs) = state
        .lock()
        .ok()
        .map(|st| (st.ws_online, st.prefs.clone()))
        .unwrap_or((false, json!({})));
    emit_to_lazy(app, state, "chat", "ws-status", json!(ws_online));
    emit_to_lazy(app, state, "chat", "settings-updated", prefs);
    emit_to_lazy(app, state, "chat", "focus-chat-input", json!(null));
    let _ = app.emit_to("main", "chat-window-state", true);
}

fn position_soft_keyboard(app: &AppHandle, state: &SharedState) {
    let Some(win) = app.get_webview_window("soft-keyboard") else {
        return;
    };
    let (wa_x, wa_y, wa_w, wa_h, _) = get_work_area_logical(app);
    let cr = get_char_screen_rect(app, state);
    let anchor = app
        .get_webview_window("chat")
        .filter(|w| w.is_visible().unwrap_or(false))
        .and_then(|w| {
            let sf = w.scale_factor().unwrap_or(1.0);
            let p = w.outer_position().ok()?;
            let s = w.outer_size().ok()?;
            Some((
                p.x as f64 / sf,
                p.y as f64 / sf,
                s.width as f64 / sf,
                s.height as f64 / sf,
            ))
        })
        .or_else(|| cr.as_ref().map(|c| (c.x, c.y, c.width, c.height)))
        .unwrap_or((200.0, 200.0, 356.0, 92.0));

    let saved = state.lock().ok().and_then(|st| {
        let p = st
            .prefs
            .get("inputHub")?
            .get("softKeyboard")?
            .get("pos")?;
        Some((p.get("x")?.as_f64()?, p.get("y")?.as_f64()?))
    });

    let (mut x, mut y) = if let Some((sx, sy)) = saved {
        (sx.round(), sy.round())
    } else {
        let mut px = (anchor.0 + (anchor.2 - SOFT_KB_W) / 2.0).round();
        let mut py = (anchor.1 + anchor.3 + 8.0).round();
        if py + SOFT_KB_H > wa_y + wa_h - 8.0 {
            let char_mid_x = cr
                .as_ref()
                .map(|c| c.x + c.width / 2.0)
                .unwrap_or(anchor.0 + anchor.2 / 2.0);
            let chat_mid_x = anchor.0 + anchor.2 / 2.0;
            px = if chat_mid_x <= char_mid_x {
                (anchor.0 - SOFT_KB_W - 10.0).round()
            } else {
                (anchor.0 + anchor.2 + 10.0).round()
            };
            py = (anchor.1 + anchor.3 - SOFT_KB_H).round();
            if px < wa_x + 8.0 || px + SOFT_KB_W > wa_x + wa_w - 8.0 {
                px = (anchor.0 + (anchor.2 - SOFT_KB_W) / 2.0).round();
                py = (anchor.1 - SOFT_KB_H - 8.0).round();
            }
        }
        (px, py)
    };
    x = x.clamp(wa_x + 8.0, (wa_x + wa_w - SOFT_KB_W - 8.0).max(wa_x + 8.0));
    y = y.clamp(wa_y + 8.0, (wa_y + wa_h - SOFT_KB_H - 8.0).max(wa_y + 8.0));

    let _ = win.set_position(Position::Logical(LogicalPosition::new(x, y)));
    set_topmost(&win, true);
    enforce_z_order(app, get_aot(state), &OVERLAY_Z_ORDER[1..]);
}

fn toggle_workbench(
    app: &AppHandle,
    state: &SharedState,
    label: &str,
    url_path: &str,
    title: &str,
    width: f64,
    height: f64,
    min_size: Option<(f64, f64)>,
    resizable: bool,
    skip_taskbar: bool,
    force_state: Option<bool>,
    state_event: &str,
    extra_payload: Option<Value>,
) {
    let exists_visible = app
        .get_webview_window(label)
        .and_then(|w| w.is_visible().ok())
        .unwrap_or(false);
    let target_open = force_state.unwrap_or(!exists_visible);

    if !target_open {
        if let Some(win) = app.get_webview_window(label) {
            // Destroy lazy workbench windows on close to reclaim WebView2 renderer RAM.
            let _ = win.close();
        }
        if label == "prompts" {
            let _ = app.emit_to("main", "prompts-window-state", false);
        }
        return;
    }

    let pinned = if label == "input-settings" {
        true
    } else {
        get_pref_pinned(state, label)
    };
    let Some(win) = build_lazy_window(
        app,
        label,
        url_path,
        title,
        width,
        height,
        true,
        resizable,
        true,
        pinned,
        skip_taskbar,
        min_size,
    ) else {
        return;
    };

    if !exists_visible {
        let (wa_x, wa_y, wa_w, wa_h, _) = get_work_area_logical(app);
        let (x, y) = if label == "input-settings" {
            (
                (wa_x + (wa_w - width) / 2.0).round(),
                (wa_y + (wa_h - height) / 2.0).round(),
            )
        } else {
            let saved = state.lock().ok().and_then(|st| {
                let p = st.prefs.get(label)?.get("pos")?;
                Some((p.get("x")?.as_f64()?, p.get("y")?.as_f64()?))
            });
            match saved {
                Some((sx, sy)) => clamp_logical_pos(app, sx, sy, width, height),
                None => (
                    (wa_x + wa_w - width - 36.0).max(wa_x + 12.0).round(),
                    (wa_y + 42.0).round(),
                ),
            }
        };
        let _ = win.set_position(Position::Logical(LogicalPosition::new(x, y)));
    }
    set_topmost(&win, pinned);
    show_frameless(&win, true);
    let _ = win.set_focus();
    if let Ok(st) = state.lock() {
        let _ = app.emit_to(label, "settings-updated", st.prefs.clone());
    }
    if let Some(payload) = extra_payload {
        let _ = app.emit_to(label, state_event, payload);
    } else {
        let _ = app.emit_to(label, state_event, json!({ "pinned": pinned }));
    }
    if label == "prompts" {
        let _ = app.emit_to("main", "prompts-window-state", true);
    }
}

fn quick_prompts_path(state: &SharedState) -> Option<PathBuf> {
    state
        .lock()
        .ok()
        .and_then(|st| st.stage1_prefs_path.parent().map(|p| p.join("quick_prompts.json")))
}

fn seed_quick_prompts_if_absent(dst: &PathBuf) {
    if dst.exists() {
        return;
    }
    if let Some(root) = dst.parent().and_then(|p| p.parent()) {
        let src = root
            .parent()
            .map(|p| p.join("HajimiPet").join("data").join("quick_prompts.json"));
        if let Some(src_path) = src {
            if let Ok(content) = fs::read_to_string(&src_path) {
                if let Some(parent) = dst.parent() {
                    let _ = fs::create_dir_all(parent);
                }
                let _ = fs::write(dst, content);
            }
        }
    }
}

// ============================================================
// Stage 2: Char / Prefs / System Commands (16)
// ============================================================

#[tauri::command]
pub fn report_char_rect(state: tauri::State<'_, SharedState>, rect: Option<Value>) {
    let Some(r) = rect.and_then(|v| v.as_object().cloned()) else {
        return;
    };
    let x = r.get("x").and_then(|v| v.as_f64()).unwrap_or(0.0);
    let y = r.get("y").and_then(|v| v.as_f64()).unwrap_or(0.0);
    let width = r.get("width").and_then(|v| v.as_f64()).unwrap_or(0.0);
    let height = r.get("height").and_then(|v| v.as_f64()).unwrap_or(0.0);
    if width <= 10.0 || height <= 10.0 {
        return;
    }
    if let Ok(mut st) = state.lock() {
        st.char_rect = Some(CharRect {
            x,
            y,
            width,
            height,
            head_top: r.get("headTop").and_then(|v| v.as_f64()),
            band_left: r.get("bandLeft").and_then(|v| v.as_f64()),
            band_right: r.get("bandRight").and_then(|v| v.as_f64()),
        });
    }
}

pub fn open_dock_action_internal(app: &AppHandle, state: &SharedState, action_id: &str) {
    match action_id {
        "chat" => toggle_chat_internal(app, state, None),
        "prompts" => toggle_workbench(
            app,
            state,
            "prompts",
            "frontend/src/prompts.html",
            "快捷提示词本",
            416.0,
            468.0,
            Some((360.0, 380.0)),
            true,
            true,
            None,
            "prompts-state",
            None,
        ),
        "history" => toggle_workbench(
            app,
            state,
            "monitor",
            "frontend/src/monitor.html",
            "监控与会话总管",
            438.0,
            428.0,
            Some((380.0, 360.0)),
            true,
            true,
            None,
            "monitor-state",
            None,
        ),
        "voice" => toggle_workbench(
            app,
            state,
            "input-settings",
            "frontend/src/input-settings.html",
            "输入与语音设置",
            540.0,
            660.0,
            Some((480.0, 560.0)),
            true,
            false,
            Some(true),
            "input-settings-tab",
            Some(json!("voice")),
        ),
        _ => {}
    }
}

#[tauri::command]
pub async fn open_context_menu(
    app: AppHandle,
    state: tauri::State<'_, SharedState>,
) -> Result<(), String> {
    let Some(win) = build_lazy_window(
        &app,
        "menu",
        "frontend/src/tray-menu.html",
        "哈基米菜单",
        MENU_W,
        MENU_H,
        true,
        false,
        true,
        true,
        true,
        None,
    ) else {
        return Ok(());
    };
    let s = get_ui_scale(state.inner());
    let (px, py) = get_cursor_pos_phys().unwrap_or((800, 500));
    let (wa_x, wa_y, wa_w, wa_h, sf) = get_monitor_bounds_logical(&app, px, py);
    let cx = px as f64 / sf;
    let cy = py as f64 / sf;
    let mw = (MENU_W * s).round();
    let mh = ((MENU_H * s).round()).min((wa_h - 16.0).max(460.0));
    let mut x = (cx + 12.0).round();
    let mut y = (cy - 40.0).round();
    if x + mw > wa_x + wa_w - 8.0 {
        x = (cx - mw - 12.0).round();
    }
    if x < wa_x + 8.0 {
        x = wa_x + 8.0;
    }
    if y + mh > wa_y + wa_h - 8.0 {
        y = (wa_y + wa_h - mh - 8.0).round();
    }
    if y < wa_y + 8.0 {
        y = wa_y + 8.0;
    }

    let _ = win.set_size(Size::Logical(LogicalSize::new(mw, mh)));
    let _ = win.set_position(Position::Logical(LogicalPosition::new(x, y)));
    let payload = match state.lock() {
        Ok(st) => {
            let mut out = st.prefs.clone();
            if let Some(obj) = out.as_object_mut() {
                obj.insert("skins".to_string(), st.available_skins.clone());
                obj.insert("modelExpressions".to_string(), st.model_expressions.clone());
                obj.insert("agyOnline".to_string(), json!(true));
            }
            out
        }
        Err(_) => json!({}),
    };
    emit_to_lazy(&app, state.inner(), "menu", "tray-menu-state", payload.clone());
    show_frameless(&win, true);
    let _ = win.set_focus();
    enforce_z_order(&app, get_aot(state.inner()), &OVERLAY_Z_ORDER[1..]);

    let app_c = app.clone();
    thread::spawn(move || {
        if let Ok((200, body)) = http_get(BACKEND_ADDR, "/api/brain/status", 1200) {
            if let Ok(st_json) = serde_json::from_str::<Value>(&body) {
                let mut enriched = payload;
                if let Some(obj) = enriched.as_object_mut() {
                    obj.insert(
                        "agyOnline".to_string(),
                        json!(st_json.get("online").and_then(|v| v.as_bool()).unwrap_or(false)),
                    );
                    obj.insert(
                        "agyTaskNotify".to_string(),
                        json!(st_json
                            .get("agy_task_notify")
                            .and_then(|v| v.as_bool())
                            .unwrap_or(true)),
                    );
                    if let Some(n) = st_json.get("active_character_name") {
                        obj.insert("activeCharacterName".to_string(), n.clone());
                    }
                    if let Some(n) = st_json.get("active_persona_name") {
                        obj.insert("activePersonaName".to_string(), n.clone());
                    }
                    if let Some(o) = st_json.get("persona_overridden") {
                        obj.insert("personaOverridden".to_string(), o.clone());
                    }
                }
                let _ = app_c.emit_to("menu", "tray-menu-state", enriched);
            }
        }
    });
    Ok(())
}

#[tauri::command]
pub fn close_tray_menu(app: AppHandle) {
    if let Some(w) = app.get_webview_window("menu") {
        hide_frameless(&w);
    }
}

#[tauri::command]
pub fn switch_mode(app: AppHandle, state: tauri::State<'_, SharedState>, mode: Option<String>) {
    let next = match mode.as_deref() {
        Some("chibi") => "chibi",
        _ => "full",
    };
    let scale = get_ui_scale(state.inner());
    let (nw, nh) = get_dynamic_canvas_size(next, scale);
    let prefs_clone = {
        let mut st = match state.lock() {
            Ok(g) => g,
            Err(_) => return,
        };
        st.locked_w = nw;
        st.locked_h = nh;
        if let Some(obj) = st.prefs.as_object_mut() {
            obj.insert("mode".to_string(), json!(next));
        }
        save_stage1_prefs(&st.stage1_prefs_path, &st.prefs);
        st.prefs.clone()
    };
    if let Some(w) = app.get_webview_window("main") {
        let _ = w.set_size(Size::Logical(LogicalSize::new(nw, nh)));
    }
    let _ = app.emit_to("main", "mode-changed", json!(next));
    broadcast_settings(&app, &prefs_clone);
}

#[tauri::command]
pub fn switch_skin(app: AppHandle, state: tauri::State<'_, SharedState>, skin_id: Option<String>) {
    let Some(id) = skin_id.filter(|s| !s.is_empty()) else {
        return;
    };
    let prefs_clone = {
        let mut st = match state.lock() {
            Ok(g) => g,
            Err(_) => return,
        };
        st.active_skin_id = id.clone();
        if let Some(obj) = st.prefs.as_object_mut() {
            obj.insert("skinId".to_string(), json!(id));
        }
        save_stage1_prefs(&st.stage1_prefs_path, &st.prefs);
        st.prefs.clone()
    };
    let _ = app.emit_to("main", "skin-changed", json!(id));
    broadcast_settings(&app, &prefs_clone);
}

#[tauri::command]
pub fn preview_scale(app: AppHandle, state: tauri::State<'_, SharedState>, scale: Option<f64>) {
    let Some(s) = scale.filter(|v| v.is_finite()) else {
        return;
    };
    let clamped = s.clamp(0.5, 1.5);
    let mode = get_mode(state.inner());
    let (nw, nh) = get_dynamic_canvas_size(&mode, clamped);
    let (cx, cy) = {
        let mut st = match state.lock() {
            Ok(g) => g,
            Err(_) => return,
        };
        let old_w = st.locked_w;
        let old_h = st.locked_h;
        let (lx, ly) = if let Some(win) = app.get_webview_window("main") {
            let sf = win.scale_factor().unwrap_or(1.0);
            let op = win
                .outer_position()
                .unwrap_or(PhysicalPosition { x: 0, y: 0 });
            (
                op.x as f64 / sf + (old_w - nw) * 0.5,
                op.y as f64 / sf + (old_h - nh),
            )
        } else {
            get_bottom_right_logical(&app, nw, nh)
        };
        st.locked_w = nw;
        st.locked_h = nh;
        clamp_logical_pos(&app, lx, ly, nw, nh)
    };
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.set_size(Size::Logical(LogicalSize::new(nw, nh)));
        let _ = win.set_position(Position::Logical(LogicalPosition::new(cx, cy)));
    }
}

#[tauri::command]
pub fn set_scale(app: AppHandle, state: tauri::State<'_, SharedState>, scale: Option<f64>) {
    if let Some(s) = scale.filter(|v| v.is_finite()) {
        apply_scale(&app, state.inner(), s);
    }
}

#[tauri::command]
pub fn set_gaze_mode(app: AppHandle, state: tauri::State<'_, SharedState>, mode: Option<String>) {
    let m = mode.unwrap_or_else(|| "smart".to_string());
    let prefs_clone = {
        let mut st = match state.lock() {
            Ok(g) => g,
            Err(_) => return,
        };
        if let Some(obj) = st.prefs.as_object_mut() {
            obj.insert("gazeMode".to_string(), json!(m));
        }
        save_stage1_prefs(&st.stage1_prefs_path, &st.prefs);
        st.prefs.clone()
    };
    broadcast_settings(&app, &prefs_clone);
}

#[tauri::command]
pub fn set_idle_expr_mode(
    app: AppHandle,
    state: tauri::State<'_, SharedState>,
    mode: Option<String>,
) {
    let m = mode.unwrap_or_else(|| "calm".to_string());
    let prefs_clone = {
        let mut st = match state.lock() {
            Ok(g) => g,
            Err(_) => return,
        };
        if let Some(obj) = st.prefs.as_object_mut() {
            obj.insert("idleExprMode".to_string(), json!(m));
        }
        save_stage1_prefs(&st.stage1_prefs_path, &st.prefs);
        st.prefs.clone()
    };
    broadcast_settings(&app, &prefs_clone);
}

#[tauri::command]
pub fn set_touch_notify_ai(
    app: AppHandle,
    state: tauri::State<'_, SharedState>,
    flag: Option<bool>,
) {
    let next = flag.unwrap_or(true);
    let prefs_clone = {
        let mut st = match state.lock() {
            Ok(g) => g,
            Err(_) => return,
        };
        if let Some(obj) = st.prefs.as_object_mut() {
            obj.insert("touchNotifyAI".to_string(), json!(next));
        }
        save_stage1_prefs(&st.stage1_prefs_path, &st.prefs);
        st.prefs.clone()
    };
    broadcast_settings(&app, &prefs_clone);
}

#[tauri::command]
pub fn set_voice_dock_icon(
    app: AppHandle,
    state: tauri::State<'_, SharedState>,
    flag: Option<bool>,
) {
    let next = flag.unwrap_or(false);
    let prefs_clone = {
        let mut st = match state.lock() {
            Ok(g) => g,
            Err(_) => return,
        };
        if let Some(obj) = st.prefs.as_object_mut() {
            obj.insert("showVoiceDockIcon".to_string(), json!(next));
        }
        save_stage1_prefs(&st.stage1_prefs_path, &st.prefs);
        st.prefs.clone()
    };
    broadcast_settings(&app, &prefs_clone);
}

#[tauri::command]
pub fn set_touch_combo_gap(
    app: AppHandle,
    state: tauri::State<'_, SharedState>,
    ms: Option<i64>,
) {
    let next = ms.unwrap_or(1000).clamp(200, 5000);
    let prefs_clone = {
        let mut st = match state.lock() {
            Ok(g) => g,
            Err(_) => return,
        };
        if let Some(obj) = st.prefs.as_object_mut() {
            obj.insert("touchComboGapMs".to_string(), json!(next));
        }
        save_stage1_prefs(&st.stage1_prefs_path, &st.prefs);
        st.prefs.clone()
    };
    broadcast_settings(&app, &prefs_clone);
}

#[tauri::command]
pub fn set_always_on_top(
    app: AppHandle,
    state: tauri::State<'_, SharedState>,
    flag: Option<bool>,
) {
    let next_aot = flag.unwrap_or(true);
    let prefs_clone = {
        let mut st = match state.lock() {
            Ok(g) => g,
            Err(_) => return,
        };
        if let Some(obj) = st.prefs.as_object_mut() {
            obj.insert("alwaysOnTop".to_string(), json!(next_aot));
        }
        save_stage1_prefs(&st.stage1_prefs_path, &st.prefs);
        st.prefs.clone()
    };
    for label in OVERLAY_Z_ORDER {
        if let Some(w) = app.get_webview_window(label) {
            set_topmost(&w, next_aot);
        }
    }
    enforce_z_order(&app, next_aot, OVERLAY_Z_ORDER);
    broadcast_settings(&app, &prefs_clone);
}

#[tauri::command]
pub fn set_font(
    app: AppHandle,
    state: tauri::State<'_, SharedState>,
    font_patch: Option<Value>,
) {
    let Some(patch) = font_patch else {
        return;
    };
    let prefs_clone = merge_prefs_patch(state.inner(), "font", &patch);
    broadcast_settings(&app, &prefs_clone);
}

#[tauri::command]
pub fn reset_position(app: AppHandle, state: tauri::State<'_, SharedState>) {
    let (lw, lh) = state
        .lock()
        .ok()
        .map(|st| (st.locked_w, st.locked_h))
        .unwrap_or((480.0, 642.0));
    let (bx, by) = get_bottom_right_logical(&app, lw, lh);
    if let Some(w) = app.get_webview_window("main") {
        let _ = w.set_position(Position::Logical(LogicalPosition::new(bx, by)));
    }
    if let Ok(mut st) = state.lock() {
        if let Some(obj) = st.prefs.as_object_mut() {
            obj.insert("windowPos".to_string(), json!({ "x": bx, "y": by }));
        }
        save_stage1_prefs(&st.stage1_prefs_path, &st.prefs);
    }
}

#[tauri::command]
pub fn quit_app(app: AppHandle) {
    let _ = thread::spawn(|| {
        let _ = http_post_json(BACKEND_ADDR, "/api/shutdown", "{}", 450);
    })
    .join();
    app.exit(0);
}

// ============================================================
// Stage 2: Model Expressions (3)
// ============================================================

#[tauri::command]
pub fn sync_model_expressions(state: tauri::State<'_, SharedState>, list: Option<Value>) {
    if let Ok(mut st) = state.lock() {
        st.model_expressions = list.unwrap_or_else(|| json!([]));
    }
}

#[tauri::command]
pub fn toggle_model_expression(app: AppHandle, idx: Option<Value>) {
    let _ = app.emit_to("main", "toggle-model-expression", idx.unwrap_or(Value::Null));
}

#[tauri::command]
pub fn reset_model_expressions(app: AppHandle) {
    let _ = app.emit_to("main", "reset-model-expressions", ());
}

// ============================================================
// Stage 2: Brain / WS Relays (6)
// ============================================================

#[tauri::command]
pub fn set_brain_config(
    app: AppHandle,
    state: tauri::State<'_, SharedState>,
    brain_patch: Option<Value>,
) {
    let Some(patch) = brain_patch else {
        return;
    };
    let prefs_clone = merge_prefs_patch(state.inner(), "brain", &patch);
    broadcast_settings(&app, &prefs_clone);
    let body = serde_json::to_string(&patch).unwrap_or_else(|_| "{}".to_string());
    thread::spawn(move || {
        let _ = http_post_json(BACKEND_ADDR, "/api/brain/config", &body, 1500);
    });
}

#[tauri::command]
pub async fn new_brain_session(
    app: AppHandle,
    state: tauri::State<'_, SharedState>,
) -> Result<Value, String> {
    let result = tauri::async_runtime::spawn_blocking(|| {
        http_post_json(BACKEND_ADDR, "/api/brain/new-session", "{}", 2500)
    })
    .await
    .ok()
    .and_then(|r| r.ok());

    if let Some((200, body)) = result {
        let parsed = serde_json::from_str::<Value>(&body).unwrap_or_else(|_| json!({ "ok": true }));
        let _ = app.emit_to("main", "pet-life-signal", json!({ "type": "topic_reset" }));
        show_bubble_internal(
            &app,
            state.inner(),
            "好哒！已经开启全新话题，之前聊的先放一边啦~".to_string(),
            4500,
            json!({}),
        );
        return Ok(parsed);
    }
    Ok(json!({ "ok": false }))
}

#[tauri::command]
pub async fn open_agy_window() -> Value {
    let result = tauri::async_runtime::spawn_blocking(|| {
        http_post_json(BACKEND_ADDR, "/api/brain/open-agy", "{}", 2500)
    })
    .await
    .ok()
    .and_then(|r| r.ok());
    match result {
        Some((200, body)) => {
            serde_json::from_str::<Value>(&body).unwrap_or_else(|_| json!({ "ok": true }))
        }
        _ => json!({ "ok": false }),
    }
}

#[tauri::command]
pub fn pet_life_signal(app: AppHandle, signal: Option<Value>) {
    let _ = app.emit_to("main", "pet-life-signal", signal.unwrap_or_else(|| json!({})));
}

#[tauri::command]
pub fn forward_chat_stream(app: AppHandle, payload: Option<Value>) {
    let _ = app.emit_to("chat", "chat-stream-event", payload.unwrap_or_else(|| json!({})));
}

#[tauri::command]
pub fn report_ws_status(app: AppHandle, state: tauri::State<'_, SharedState>, online: Option<bool>) {
    let is_online = online.unwrap_or(false);
    if let Ok(mut st) = state.lock() {
        st.ws_online = is_online;
    }
    let _ = app.emit_to("chat", "ws-status", is_online);
}

// ============================================================
// Stage 2: Chat & Soft Keyboard (14)
// ============================================================

#[tauri::command]
pub async fn toggle_chat_window(
    app: AppHandle,
    state: tauri::State<'_, SharedState>,
    force_state: Option<bool>,
) -> Result<(), String> {
    toggle_chat_internal(&app, state.inner(), force_state);
    Ok(())
}

#[tauri::command]
pub fn close_chat_window(app: AppHandle, state: tauri::State<'_, SharedState>) {
    toggle_chat_internal(&app, state.inner(), Some(false));
}

#[tauri::command]
pub fn chat_ui_ready(app: AppHandle) {
    let _ = app.emit_to("chat", "focus-chat-input", ());
}

#[tauri::command]
pub fn set_chat_drawer(app: AppHandle, state: tauri::State<'_, SharedState>, open: Option<bool>) {
    if let Ok(mut st) = state.lock() {
        st.chat_drawer_open = open.unwrap_or(false);
    }
    position_chat_window(&app, state.inner());
}

#[tauri::command]
pub fn set_chat_mode(app: AppHandle, state: tauri::State<'_, SharedState>, mode: Option<String>) {
    let next = if mode.as_deref() == Some("phone") {
        "phone"
    } else {
        "normal"
    };
    let prefs_clone = {
        let mut st = match state.lock() {
            Ok(g) => g,
            Err(_) => return,
        };
        if let Some(obj) = st.prefs.as_object_mut() {
            obj.insert("chatMode".to_string(), json!(next));
        }
        save_stage1_prefs(&st.stage1_prefs_path, &st.prefs);
        st.prefs.clone()
    };
    position_chat_window(&app, state.inner());
    broadcast_settings(&app, &prefs_clone);
}

#[tauri::command]
pub fn set_chat_extra_height(
    app: AppHandle,
    state: tauri::State<'_, SharedState>,
    extra_h: Option<f64>,
) {
    if let Ok(mut st) = state.lock() {
        st.chat_extra_height = extra_h.unwrap_or(0.0).clamp(0.0, 300.0);
    }
    position_chat_window(&app, state.inner());
}

#[tauri::command]
pub fn send_chat_message(app: AppHandle, payload: Option<Value>) {
    let _ = app.emit_to("main", "incoming-chat-send", payload.unwrap_or_else(|| json!({})));
}

#[tauri::command]
pub fn set_input_hub_prefs(
    app: AppHandle,
    state: tauri::State<'_, SharedState>,
    patch: Option<Value>,
) {
    let Some(p) = patch else {
        return;
    };
    let prefs_clone = merge_prefs_patch(state.inner(), "inputHub", &p);
    broadcast_settings(&app, &prefs_clone);
}

#[tauri::command]
pub async fn toggle_soft_keyboard(
    app: AppHandle,
    state: tauri::State<'_, SharedState>,
    force_state: Option<bool>,
) -> Result<(), String> {
    let vis = app
        .get_webview_window("soft-keyboard")
        .and_then(|w| w.is_visible().ok())
        .unwrap_or(false);
    let target = force_state.unwrap_or(!vis);
    if !target {
        if let Some(w) = app.get_webview_window("soft-keyboard") {
            hide_frameless(&w);
        }
        let _ = app.emit_to("chat", "soft-keyboard-state", false);
        return Ok(());
    }
    let Some(win) = build_lazy_window(
        &app,
        "soft-keyboard",
        "frontend/src/soft-keyboard.html",
        "哈基米软键盘",
        SOFT_KB_W,
        SOFT_KB_H,
        true,
        false,
        false,
        true,
        true,
        None,
    ) else {
        return Ok(());
    };
    position_soft_keyboard(&app, state.inner());
    show_frameless(&win, false);
    let _ = app.emit_to("chat", "soft-keyboard-state", true);
    Ok(())
}

#[tauri::command]
pub fn close_soft_keyboard(app: AppHandle) {
    if let Some(w) = app.get_webview_window("soft-keyboard") {
        hide_frameless(&w);
    }
    let _ = app.emit_to("chat", "soft-keyboard-state", false);
}

#[tauri::command]
pub fn soft_keyboard_action(app: AppHandle, action: Option<Value>) {
    let _ = app.emit_to(
        "chat",
        "soft-keyboard-action",
        action.unwrap_or_else(|| json!({})),
    );
}

#[tauri::command]
pub fn soft_keyboard_drag_start(app: AppHandle, state: tauri::State<'_, SharedState>) {
    #[cfg(windows)]
    {
        use crate::win32_ops::get_win_rect_phys;
        if let Some(win) = app.get_webview_window("soft-keyboard") {
            if let (Some((cx, cy)), Some((wx, wy, ww, wh))) =
                (get_cursor_pos_phys(), get_win_rect_phys(&win))
            {
                if let Ok(mut st) = state.lock() {
                    st.kb_drag_origin = Some(DragOrigin {
                        cursor_x: cx,
                        cursor_y: cy,
                        win_x: wx,
                        win_y: wy,
                        phys_w: ww,
                        phys_h: wh,
                    });
                }
            }
        }
    }
}

#[tauri::command]
pub fn soft_keyboard_drag_move(app: AppHandle, state: tauri::State<'_, SharedState>) {
    #[cfg(windows)]
    {
        use windows_sys::Win32::UI::WindowsAndMessaging::{
            SetWindowPos, SWP_NOACTIVATE, SWP_NOZORDER,
        };
        let origin = state.lock().ok().and_then(|st| st.kb_drag_origin.clone());
        let Some(orig) = origin else {
            return;
        };
        let Some((cx, cy)) = get_cursor_pos_phys() else {
            return;
        };
        if let Some(win) = app.get_webview_window("soft-keyboard") {
            if let Some(hwnd) = get_hwnd(&win) {
                unsafe {
                    SetWindowPos(
                        hwnd,
                        std::ptr::null_mut(),
                        orig.win_x + (cx - orig.cursor_x),
                        orig.win_y + (cy - orig.cursor_y),
                        orig.phys_w,
                        orig.phys_h,
                        SWP_NOZORDER | SWP_NOACTIVATE,
                    );
                }
            }
        }
    }
}

#[tauri::command]
pub fn soft_keyboard_drag_end(app: AppHandle, state: tauri::State<'_, SharedState>) {
    if let Ok(mut st) = state.lock() {
        st.kb_drag_origin = None;
        if let Some(win) = app.get_webview_window("soft-keyboard") {
            if let Ok(pos) = win.outer_position() {
                let sf = win.scale_factor().unwrap_or(1.0);
                let lx = (pos.x as f64 / sf).round();
                let ly = (pos.y as f64 / sf).round();
                let hub = st
                    .prefs
                    .as_object_mut()
                    .unwrap()
                    .entry("inputHub".to_string())
                    .or_insert_with(|| json!({}));
                if let Some(hub_obj) = hub.as_object_mut() {
                    let kb = hub_obj
                        .entry("softKeyboard".to_string())
                        .or_insert_with(|| json!({}));
                    if let Some(kb_obj) = kb.as_object_mut() {
                        kb_obj.insert("pos".to_string(), json!({ "x": lx, "y": ly }));
                    }
                }
                save_stage1_prefs(&st.stage1_prefs_path, &st.prefs);
            }
        }
    }
    enforce_z_order(&app, get_aot(state.inner()), &OVERLAY_Z_ORDER[1..]);
}

// ============================================================
// Stage 2: Bubble / BgTasks / ImageViewer / Screenshot (11)
// ============================================================

#[tauri::command]
pub async fn show_bubble(
    app: AppHandle,
    state: tauri::State<'_, SharedState>,
    text: Option<String>,
    auto_hide_ms: Option<u64>,
    options: Option<Value>,
) -> Result<(), String> {
    show_bubble_internal(
        &app,
        state.inner(),
        text.unwrap_or_default(),
        auto_hide_ms.unwrap_or(10000),
        options.unwrap_or_else(|| json!({})),
    );
    Ok(())
}

#[tauri::command]
pub fn close_bubble(app: AppHandle, state: tauri::State<'_, SharedState>) {
    hide_bubble_internal(&app, state.inner());
}

#[tauri::command]
pub fn bubble_hover(state: tauri::State<'_, SharedState>, hovering: Option<bool>) {
    if let Ok(mut st) = state.lock() {
        st.bubble_hovering = hovering.unwrap_or(false);
        if st.bubble_hovering {
            st.bubble_hide_seq = st.bubble_hide_seq.wrapping_add(1);
        }
    }
}

#[tauri::command]
pub fn set_bubble_interactive(
    app: AppHandle,
    state: tauri::State<'_, SharedState>,
    interactive: Option<bool>,
) {
    let ignore = !interactive.unwrap_or(false);
    if let Ok(mut st) = state.lock() {
        if st.bubble_ignore_mouse == ignore {
            return;
        }
        st.bubble_ignore_mouse = ignore;
    }
    if let Some(w) = app.get_webview_window("bubble") {
        set_click_through(&w, ignore);
    }
}

#[tauri::command]
pub async fn update_background_tasks(
    app: AppHandle,
    state: tauri::State<'_, SharedState>,
    tasks: Option<Value>,
) -> Result<(), String> {
    let list = tasks
        .and_then(|v| v.as_array().cloned())
        .unwrap_or_default();
    if list.is_empty() {
        if let Ok(mut st) = state.lock() {
            st.bg_tasks_ignore_mouse = true;
        }
        if let Some(w) = app.get_webview_window("bg-tasks") {
            set_click_through(&w, true);
            hide_frameless(&w);
        }
        return Ok(());
    }
    let aot = get_aot(state.inner());
    let Some(win) = build_lazy_window(
        &app,
        "bg-tasks",
        "frontend/src/bg-tasks.html",
        "后台任务",
        BG_TASKS_W,
        BG_TASKS_H,
        true,
        false,
        false,
        aot,
        true,
        None,
    ) else {
        return Ok(());
    };
    let side = position_bg_tasks_window(&app, state.inner());
    if !win.is_visible().unwrap_or(false) {
        set_click_through(&win, true);
        if let Ok(mut st) = state.lock() {
            st.bg_tasks_ignore_mouse = true;
        }
        show_frameless(&win, false);
        enforce_z_order(&app, aot, &OVERLAY_Z_ORDER[1..]);
    }
    emit_to_lazy(
        &app,
        state.inner(),
        "bg-tasks",
        "background-tasks-update",
        json!({ "tasks": list, "side": side }),
    );
    Ok(())
}

#[tauri::command]
pub fn set_bg_tasks_interactive(
    app: AppHandle,
    state: tauri::State<'_, SharedState>,
    interactive: Option<bool>,
) {
    let ignore = !interactive.unwrap_or(false);
    if let Ok(mut st) = state.lock() {
        if st.bg_tasks_ignore_mouse == ignore {
            return;
        }
        st.bg_tasks_ignore_mouse = ignore;
    }
    if let Some(w) = app.get_webview_window("bg-tasks") {
        set_click_through(&w, ignore);
    }
}

#[tauri::command]
pub fn activate_background_task(
    app: AppHandle,
    state: tauri::State<'_, SharedState>,
    payload: Option<Value>,
) {
    let tab = payload
        .and_then(|p| p.get("tab").and_then(|v| v.as_str()).map(String::from))
        .unwrap_or_else(|| "tasks".to_string());
    toggle_workbench(
        &app,
        state.inner(),
        "monitor",
        "frontend/src/monitor.html",
        "运行监控",
        438.0,
        428.0,
        None,
        false,
        true,
        Some(true),
        "monitor-state",
        Some(json!({ "initialTab": tab, "pinned": get_pref_pinned(state.inner(), "monitor") })),
    );
}

#[tauri::command]
pub async fn open_image_viewer(app: AppHandle, payload: Option<Value>) {
    let Some(data) = payload else {
        return;
    };
    let (wa_x, wa_y, wa_w, wa_h, _) = get_work_area_logical(&app);
    let vw = (wa_w * 0.72).round().clamp(640.0, 1100.0);
    let vh = (wa_h * 0.78).round().clamp(500.0, 820.0);
    let Some(win) = build_lazy_window(
        &app,
        "image-viewer",
        "frontend/src/image-viewer.html",
        "图片查看器",
        vw,
        vh,
        true,
        true,
        true,
        true,
        false,
        Some((640.0, 500.0)),
    ) else {
        return;
    };
    let _ = win.set_size(Size::Logical(LogicalSize::new(vw, vh)));
    let _ = win.set_position(Position::Logical(LogicalPosition::new(
        (wa_x + (wa_w - vw) / 2.0).round(),
        (wa_y + (wa_h - vh) / 2.0).round(),
    )));
    show_frameless(&win, true);
    let _ = win.set_focus();
    emit_to_lazy(&app, app.state::<SharedState>().inner(), "image-viewer", "image-viewer-data", data);
}

#[tauri::command]
pub fn close_image_viewer(app: AppHandle) {
    if let Some(w) = app.get_webview_window("image-viewer") {
        let _ = w.close();
    }
}

#[tauri::command]
pub fn submit_screenshot_region(
    app: AppHandle,
    state: tauri::State<'_, SharedState>,
    region: Option<Value>,
) {
    if let Some(w) = app.get_webview_window("screenshot") {
        hide_frameless(&w);
    }
    let tx = state.lock().ok().and_then(|mut st| st.screenshot_tx.take());
    if let Some(sender) = tx {
        let _ = sender.send(region.unwrap_or_else(|| json!({ "canceled": true })));
    }
}

#[tauri::command]
pub async fn start_region_screenshot(
    app: AppHandle,
    state: tauri::State<'_, SharedState>,
    opts: Option<Value>,
) -> Result<Value, String> {
    let busy = state
        .lock()
        .ok()
        .map(|st| st.screenshot_tx.is_some())
        .unwrap_or(false);
    if busy {
        return Ok(json!({ "ok": false, "canceled": true, "error": "截图正在进行中" }));
    }

    let auto_hide = opts
        .as_ref()
        .and_then(|o| o.get("autoHidePet").and_then(|v| v.as_bool()))
        .unwrap_or(true);

    let mut to_restore: Vec<&'static str> = Vec::new();
    if auto_hide {
        for label in ["main", "chat", "bubble", "bg-tasks", "soft-keyboard", "dock"] {
            if let Some(w) = app.get_webview_window(label) {
                if w.is_visible().unwrap_or(false) {
                    to_restore.push(label);
                    hide_frameless(&w);
                }
            }
        }
        hide_dock_internal(&app, state.inner(), true);
        thread::sleep(Duration::from_millis(55));
    }

    let (cx, cy) = get_cursor_pos_phys().unwrap_or((100, 100));
    let (bx, by, bw, bh, sf) = get_monitor_bounds_logical(&app, cx, cy);
    let phys_x = (bx * sf).round() as i32;
    let phys_y = (by * sf).round() as i32;
    let phys_w = (bw * sf).round().max(1.0) as i32;
    let phys_h = (bh * sf).round().max(1.0) as i32;

    let cap_req = json!({
        "x": phys_x,
        "y": phys_y,
        "width": phys_w,
        "height": phys_h
    })
    .to_string();

    let cap_res = tauri::async_runtime::spawn_blocking(move || {
        if let Ok((200, body)) = http_post_json(BACKEND_ADDR, "/api/input/capture-screen", &cap_req, 1800) {
            if let Ok(parsed) = serde_json::from_str::<Value>(&body) {
                if parsed.get("ok").and_then(|v| v.as_bool()) == Some(true)
                    && parsed.get("data_url").and_then(|v| v.as_str()).is_some()
                {
                    return parsed;
                }
            }
        }
        if let Some(bmp_url) = capture_screen_bmp_data_url(phys_x, phys_y, phys_w, phys_h) {
            return json!({
                "ok": true,
                "data_url": bmp_url,
                "width": phys_w,
                "height": phys_h,
                "windows": [],
                "capture_token": ""
            });
        }
        json!({ "ok": false, "error": "无法捕获屏幕画面" })
    })
    .await
    .unwrap_or_else(|_| json!({ "ok": false, "error": "截屏任务异常" }));

    let restore = |a: &AppHandle, s: &SharedState, labels: &[&str]| {
        for l in labels {
            if let Some(w) = a.get_webview_window(l) {
                show_frameless(&w, false);
            }
        }
        enforce_z_order(a, get_aot(s), OVERLAY_Z_ORDER);
        if let Some(cw) = a.get_webview_window("chat") {
            if cw.is_visible().unwrap_or(false) {
                let _ = cw.set_focus();
                let _ = a.emit_to("chat", "focus-chat-input", ());
            }
        }
    };

    if cap_res.get("ok").and_then(|v| v.as_bool()) != Some(true) {
        restore(&app, state.inner(), &to_restore);
        return Ok(cap_res);
    }

    let Some(shot_win) = build_lazy_window(
        &app,
        "screenshot",
        "frontend/src/screenshot-overlay.html",
        "区域截图",
        bw,
        bh,
        false,
        false,
        true,
        true,
        true,
        None,
    ) else {
        restore(&app, state.inner(), &to_restore);
        return Ok(json!({ "ok": false, "error": "无法创建截图遮罩窗口" }));
    };

    let (tx, rx) = mpsc::channel::<Value>();
    if let Ok(mut st) = state.lock() {
        st.screenshot_tx = Some(tx);
    }

    let _ = shot_win.set_size(Size::Logical(LogicalSize::new(bw, bh)));
    let _ = shot_win.set_position(Position::Logical(LogicalPosition::new(bx, by)));
    show_frameless(&shot_win, true);
    let _ = shot_win.set_focus();
    enforce_z_order(&app, true, &["screenshot"]);

    let init_payload = json!({
        "dataUrl": cap_res.get("data_url").cloned().unwrap_or(json!("")),
        "width": cap_res.get("width").cloned().unwrap_or(json!(phys_w)),
        "height": cap_res.get("height").cloned().unwrap_or(json!(phys_h)),
        "bounds": { "x": bx, "y": by, "width": bw, "height": bh },
        "scaleFactor": sf,
        "windows": cap_res.get("windows").cloned().unwrap_or_else(|| json!([])),
        "captureToken": cap_res.get("capture_token").cloned().unwrap_or(json!("")),
    });
    emit_to_lazy(&app, state.inner(), "screenshot", "screenshot-init", init_payload);

    let region = tauri::async_runtime::spawn_blocking(move || {
        rx.recv_timeout(Duration::from_secs(120))
            .unwrap_or_else(|_| json!({ "canceled": true }))
    })
    .await
    .unwrap_or_else(|_| json!({ "canceled": true }));

    if let Ok(mut st) = state.lock() {
        st.screenshot_tx = None;
    }
    hide_frameless(&shot_win);
    restore(&app, state.inner(), &to_restore);
    Ok(region)
}

// ============================================================
// Stage 2: Workbenches (25)
// ============================================================

#[tauri::command]
pub async fn toggle_monitor_window(
    app: AppHandle,
    state: tauri::State<'_, SharedState>,
    force_state: Option<bool>,
    initial_tab: Option<String>,
) -> Result<(), String> {
    let extra = json!({
        "pinned": get_pref_pinned(state.inner(), "monitor"),
        "initialTab": initial_tab
    });
    toggle_workbench(
        &app,
        state.inner(),
        "monitor",
        "frontend/src/monitor.html",
        "运行监控",
        438.0,
        428.0,
        None,
        false,
        true,
        force_state,
        "monitor-state",
        Some(extra),
    );
    Ok(())
}

fn close_workbench(app: &AppHandle, label: &str) {
    if let Some(win) = app.get_webview_window(label) {
        let _ = win.close();
    }
    if label == "prompts" {
        let _ = app.emit_to("main", "prompts-window-state", false);
    }
}

#[tauri::command]
pub fn close_monitor_window(app: AppHandle) {
    close_workbench(&app, "monitor");
}

#[tauri::command]
pub fn set_monitor_pinned(app: AppHandle, state: tauri::State<'_, SharedState>, pinned: Option<bool>) {
    set_pref_pinned(&app, state.inner(), "monitor", "monitor", pinned.unwrap_or(true));
}

#[tauri::command]
pub fn set_monitor_prefs(app: AppHandle, state: tauri::State<'_, SharedState>, patch: Option<Value>) {
    if let Some(p) = patch {
        let prefs = merge_prefs_patch(state.inner(), "monitor", &p);
        broadcast_settings(&app, &prefs);
    }
}

#[tauri::command]
pub async fn toggle_prompts_window(
    app: AppHandle,
    state: tauri::State<'_, SharedState>,
    force_state: Option<bool>,
) -> Result<(), String> {
    toggle_workbench(
        &app,
        state.inner(),
        "prompts",
        "frontend/src/prompts.html",
        "快捷提示词",
        416.0,
        468.0,
        None,
        false,
        true,
        force_state,
        "prompts-state",
        None,
    );
    Ok(())
}

#[tauri::command]
pub fn close_prompts_window(app: AppHandle) {
    close_workbench(&app, "prompts");
}

#[tauri::command]
pub fn set_prompts_pinned(app: AppHandle, state: tauri::State<'_, SharedState>, pinned: Option<bool>) {
    set_pref_pinned(&app, state.inner(), "prompts", "prompts", pinned.unwrap_or(true));
}

#[tauri::command]
pub fn get_quick_prompts(state: tauri::State<'_, SharedState>) -> Value {
    let Some(path) = quick_prompts_path(state.inner()) else {
        return json!([]);
    };
    seed_quick_prompts_if_absent(&path);
    fs::read_to_string(&path)
        .ok()
        .and_then(|s| serde_json::from_str::<Value>(&s).ok())
        .unwrap_or_else(|| json!([]))
}

#[tauri::command]
pub fn save_quick_prompts(state: tauri::State<'_, SharedState>, list: Value) -> Value {
    let Some(path) = quick_prompts_path(state.inner()) else {
        return json!({ "ok": false });
    };
    if let Some(parent) = path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    let tmp = path.with_extension("json.tmp");
    if let Ok(content) = serde_json::to_string_pretty(&list) {
        if fs::write(&tmp, content).is_ok() {
            let _ = fs::rename(&tmp, &path);
            return json!({ "ok": true });
        }
    }
    json!({ "ok": false })
}

#[tauri::command]
pub async fn toggle_studio_window(
    app: AppHandle,
    state: tauri::State<'_, SharedState>,
    force_state: Option<bool>,
) -> Result<(), String> {
    toggle_workbench(
        &app,
        state.inner(),
        "studio",
        "frontend/src/studio.html",
        "工坊",
        780.0,
        680.0,
        Some((640.0, 540.0)),
        true,
        true,
        force_state,
        "studio-state",
        None,
    );
    Ok(())
}

#[tauri::command]
pub fn close_studio_window(app: AppHandle) {
    close_workbench(&app, "studio");
}

#[tauri::command]
pub fn set_studio_pinned(app: AppHandle, state: tauri::State<'_, SharedState>, pinned: Option<bool>) {
    set_pref_pinned(&app, state.inner(), "studio", "studio", pinned.unwrap_or(true));
}

#[tauri::command]
pub async fn toggle_memory_window(
    app: AppHandle,
    state: tauri::State<'_, SharedState>,
    force_state: Option<bool>,
) -> Result<(), String> {
    toggle_workbench(
        &app,
        state.inner(),
        "memory",
        "frontend/src/memory.html",
        "记忆库",
        510.0,
        590.0,
        None,
        false,
        true,
        force_state,
        "memory-state",
        None,
    );
    Ok(())
}

#[tauri::command]
pub fn close_memory_window(app: AppHandle) {
    close_workbench(&app, "memory");
}

#[tauri::command]
pub fn set_memory_pinned(app: AppHandle, state: tauri::State<'_, SharedState>, pinned: Option<bool>) {
    set_pref_pinned(&app, state.inner(), "memory", "memory", pinned.unwrap_or(true));
}

#[tauri::command]
pub fn memory_recorded(app: AppHandle, payload: Option<Value>) {
    let p = payload.unwrap_or_else(|| json!({}));
    let _ = app.emit_to("bubble", "memory-recorded", p.clone());
    let _ = app.emit_to("memory", "memory-recorded", p);
}

#[tauri::command]
pub async fn toggle_tasks_window(
    app: AppHandle,
    state: tauri::State<'_, SharedState>,
    force_state: Option<bool>,
) -> Result<(), String> {
    toggle_workbench(
        &app,
        state.inner(),
        "tasks",
        "frontend/src/tasks.html",
        "任务中心",
        470.0,
        540.0,
        None,
        false,
        true,
        force_state,
        "tasks-state",
        None,
    );
    Ok(())
}

#[tauri::command]
pub fn close_tasks_window(app: AppHandle) {
    close_workbench(&app, "tasks");
}

#[tauri::command]
pub fn set_tasks_pinned(app: AppHandle, state: tauri::State<'_, SharedState>, pinned: Option<bool>) {
    set_pref_pinned(&app, state.inner(), "tasks", "tasks", pinned.unwrap_or(true));
}

#[tauri::command]
pub async fn toggle_journal_window(
    app: AppHandle,
    state: tauri::State<'_, SharedState>,
    force_state: Option<bool>,
    initial_tab: Option<String>,
) -> Result<(), String> {
    let extra = json!({
        "pinned": get_pref_pinned(state.inner(), "journal"),
        "initialTab": initial_tab
    });
    toggle_workbench(
        &app,
        state.inner(),
        "journal",
        "frontend/src/journal.html",
        "手账",
        530.0,
        610.0,
        None,
        false,
        true,
        force_state,
        "journal-state",
        Some(extra),
    );
    Ok(())
}

#[tauri::command]
pub fn close_journal_window(app: AppHandle) {
    close_workbench(&app, "journal");
}

#[tauri::command]
pub fn set_journal_pinned(app: AppHandle, state: tauri::State<'_, SharedState>, pinned: Option<bool>) {
    set_pref_pinned(&app, state.inner(), "journal", "journal", pinned.unwrap_or(true));
}

#[tauri::command]
pub fn journal_alert(app: AppHandle, payload: Option<Value>) {
    let p = payload.unwrap_or_else(|| json!({}));
    let _ = app.emit_to("input-settings", "journal-alert", p.clone());
    let _ = app.emit_to("journal", "journal-alert", p);
}

#[tauri::command]
pub async fn toggle_input_settings_window(
    app: AppHandle,
    state: tauri::State<'_, SharedState>,
    force_state: Option<bool>,
    initial_tab: Option<String>,
) -> Result<(), String> {
    let extra = initial_tab.map(|t| json!(t));
    toggle_workbench(
        &app,
        state.inner(),
        "input-settings",
        "frontend/src/input-settings.html",
        "设置中心",
        540.0,
        660.0,
        None,
        false,
        false,
        force_state,
        "input-settings-tab",
        extra,
    );
    Ok(())
}

#[tauri::command]
pub fn close_input_settings_window(app: AppHandle) {
    close_workbench(&app, "input-settings");
}

// ============================================================
// Stage 2: Voice & URL Font (6)
// ============================================================

#[tauri::command]
pub fn voice_speak_text(app: AppHandle, payload: Option<Value>) {
    let _ = app.emit_to("main", "voice-speak-text", payload.unwrap_or_else(|| json!({})));
}

#[tauri::command]
pub fn voice_play_url(app: AppHandle, payload: Option<Value>) {
    let _ = app.emit_to("main", "voice-play-url", payload.unwrap_or_else(|| json!({})));
}

#[tauri::command]
pub fn voice_stop_speaking(app: AppHandle) {
    let _ = app.emit_to("main", "voice-stop-speaking", ());
}

#[tauri::command]
pub fn voice_playback_state(app: AppHandle, state: Option<Value>) {
    let p = state.unwrap_or_else(|| json!({}));
    let _ = app.emit_to("bubble", "voice-playback-state", p.clone());
    let _ = app.emit_to("chat", "voice-playback-state", p);
}

#[tauri::command]
pub fn voice_settings_changed(app: AppHandle) {
    let _ = app.emit_to("main", "voice-settings-changed", ());
}

fn extract_font_url(raw: &str) -> String {
    let trimmed = raw.trim();
    if let Some(pos) = trimmed.find("http://").or_else(|| trimmed.find("https://")) {
        let slice = &trimmed[pos..];
        let end = slice
            .find(|c: char| c.is_whitespace() || c == '\'' || c == '"' || c == ')' || c == ';')
            .unwrap_or(slice.len());
        return slice[..end].to_string();
    }
    trimmed.to_string()
}

#[tauri::command]
pub async fn save_url_font(
    app: AppHandle,
    state: tauri::State<'_, SharedState>,
    raw_input: Option<String>,
) -> Result<Value, String> {
    let clean_url = extract_font_url(&raw_input.unwrap_or_default());
    if !clean_url.starts_with("http://") && !clean_url.starts_with("https://") {
        return Ok(json!({ "ok": false, "error": "请输入有效的字体链接或 @import 代码" }));
    }
    if clean_url.to_ascii_lowercase().contains("fontsapi.zeoseven.com/192/") {
        let prefs = merge_prefs_patch(state.inner(), "font", &json!({ "activeId": "yozai" }));
        broadcast_settings(&app, &prefs);
        return Ok(json!({ "ok": true, "id": "yozai", "label": "悠哉手写体" }));
    }
    let label = clean_url
        .rsplit('/')
        .next()
        .unwrap_or("网链字体")
        .split('?')
        .next()
        .unwrap_or("网链字体")
        .to_string();
    let label_clean = if label.is_empty() {
        "自定义网链字体".to_string()
    } else {
        label
    };
    let (target_id, prefs_clone) = {
        let mut st = match state.lock() {
            Ok(g) => g,
            Err(_) => return Ok(json!({ "ok": false })),
        };
        let mut saved = st
            .prefs
            .get("font")
            .and_then(|f| f.get("savedFonts"))
            .and_then(|v| v.as_array())
            .cloned()
            .unwrap_or_default();
        let existing_id = saved
            .iter()
            .find(|f| f.get("type").and_then(|v| v.as_str()) == Some("url")
                && f.get("url").and_then(|v| v.as_str()) == Some(clean_url.as_str()))
            .and_then(|f| f.get("id").and_then(|v| v.as_str()).map(String::from));
        let id = match existing_id {
            Some(e) => e,
            None => {
                let nid = format!("url_{}", unix_ms());
                saved.push(json!({
                    "id": nid,
                    "type": "url",
                    "url": clean_url,
                    "family": "",
                    "label": label_clean
                }));
                nid
            }
        };
        let font_obj = st
            .prefs
            .as_object_mut()
            .unwrap()
            .entry("font".to_string())
            .or_insert_with(|| json!({}));
        if let Some(fo) = font_obj.as_object_mut() {
            fo.insert("activeId".to_string(), json!(id));
            fo.insert("savedFonts".to_string(), json!(saved));
        }
        save_stage1_prefs(&st.stage1_prefs_path, &st.prefs);
        (id, st.prefs.clone())
    };
    broadcast_settings(&app, &prefs_clone);
    Ok(json!({ "ok": true, "id": target_id, "label": label_clean }))
}

// ============================================================
// Stage 2: Native Win32 / Dialog / Shell Commands (7)
// ============================================================

#[tauri::command]
pub fn open_logs_folder(state: tauri::State<'_, SharedState>) -> Value {
    let dir = state
        .lock()
        .ok()
        .and_then(|st| st.log_path.parent().map(|p| p.to_path_buf()));
    if let Some(d) = dir {
        if open_folder(&d).is_ok() {
            return json!({ "ok": true });
        }
    }
    json!({ "ok": false })
}

#[tauri::command]
pub fn copy_to_clipboard(text: Option<String>) -> Value {
    match clipboard_write_text(&text.unwrap_or_default()) {
        Ok(()) => json!({ "ok": true }),
        Err(e) => json!({ "ok": false, "error": e }),
    }
}

#[tauri::command]
pub fn read_from_clipboard() -> Value {
    let text = clipboard_read_text();
    let image_data_url = if text.is_empty() {
        clipboard_read_image_data_url()
    } else {
        String::new()
    };
    json!({ "text": text, "imageDataUrl": image_data_url })
}

#[tauri::command]
pub async fn export_backup_file(payload: Option<Value>) -> Value {
    let p = payload.unwrap_or_else(|| json!({}));
    let filename = p
        .get("filename")
        .and_then(|v| v.as_str())
        .unwrap_or("backup.json")
        .to_string();
    let ext = p
        .get("ext")
        .and_then(|v| v.as_str())
        .unwrap_or("json")
        .trim_start_matches('.')
        .to_string();
    let content = p
        .get("content")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let filter = format!("{} 配置文件 (*.{ext})|*.{ext}|所有文件 (*.*)|*.*", ext.to_uppercase());
    let chosen = tauri::async_runtime::spawn_blocking(move || {
        pick_save_file_dialog("导出手动备份文件", &filename, &filter)
    })
    .await
    .ok()
    .flatten();
    let Some(file_path) = chosen else {
        return json!({ "ok": false, "canceled": true });
    };
    match fs::write(&file_path, content) {
        Ok(()) => json!({ "ok": true, "filePath": file_path }),
        Err(e) => json!({ "ok": false, "error": e.to_string() }),
    }
}

#[tauri::command]
pub async fn pick_local_files() -> Value {
    let paths = tauri::async_runtime::spawn_blocking(|| {
        pick_open_files_dialog("选择任意本地文件作为对话链接或附件", "所有文件 (*.*)|*.*", true)
    })
    .await
    .unwrap_or_default();
    if paths.is_empty() {
        return json!({ "ok": false, "canceled": true, "paths": [] });
    }
    json!({ "ok": true, "canceled": false, "paths": paths })
}

#[tauri::command]
pub async fn pick_local_font(
    app: AppHandle,
    state: tauri::State<'_, SharedState>,
) -> Result<Value, String> {
    let paths = tauri::async_runtime::spawn_blocking(|| {
        pick_open_files_dialog(
            "选择本地字体文件",
            "字体文件 (*.ttf;*.otf;*.woff;*.woff2)|*.ttf;*.otf;*.woff;*.woff2",
            false,
        )
    })
    .await
    .unwrap_or_default();
    let Some(src_file) = paths.into_iter().next() else {
        return Ok(Value::Null);
    };
    let src_path = PathBuf::from(&src_file);
    let base_name = src_path
        .file_name()
        .map(|n| n.to_string_lossy().to_string())
        .unwrap_or_else(|| "custom.ttf".to_string());
    let label = src_path
        .file_stem()
        .map(|n| n.to_string_lossy().to_string())
        .unwrap_or_else(|| base_name.clone());

    let fonts_dir = state
        .lock()
        .ok()
        .and_then(|st| st.stage1_prefs_path.parent().map(|p| p.join("fonts")))
        .unwrap_or_else(|| PathBuf::from("data/fonts"));
    let _ = fs::create_dir_all(&fonts_dir);
    let dest_file = fonts_dir.join(&base_name);
    if fs::copy(&src_path, &dest_file).is_err() {
        return Ok(Value::Null);
    }
    let file_url = format!("file:///{}", dest_file.to_string_lossy().replace('\\', "/"));

    let (target_id, prefs_clone) = {
        let mut st = match state.lock() {
            Ok(g) => g,
            Err(_) => return Ok(Value::Null),
        };
        let mut saved = st
            .prefs
            .get("font")
            .and_then(|f| f.get("savedFonts"))
            .and_then(|v| v.as_array())
            .cloned()
            .unwrap_or_default();
        let existing_id = saved
            .iter()
            .find(|f| f.get("type").and_then(|v| v.as_str()) == Some("local")
                && f.get("url").and_then(|v| v.as_str()) == Some(file_url.as_str()))
            .and_then(|f| f.get("id").and_then(|v| v.as_str()).map(String::from));
        let id = match existing_id {
            Some(e) => e,
            None => {
                let nid = format!("local_{}", unix_ms());
                saved.push(json!({
                    "id": nid,
                    "type": "local",
                    "url": file_url,
                    "label": label
                }));
                nid
            }
        };
        let font_obj = st
            .prefs
            .as_object_mut()
            .unwrap()
            .entry("font".to_string())
            .or_insert_with(|| json!({}));
        if let Some(fo) = font_obj.as_object_mut() {
            fo.insert("activeId".to_string(), json!(id));
            fo.insert("savedFonts".to_string(), json!(saved));
        }
        save_stage1_prefs(&st.stage1_prefs_path, &st.prefs);
        (id, st.prefs.clone())
    };
    broadcast_settings(&app, &prefs_clone);
    Ok(json!({
        "id": target_id,
        "label": label,
        "localFileUrl": file_url,
        "localFileName": base_name
    }))
}

#[tauri::command]
pub async fn import_skin_pack(
    app: AppHandle,
    state: tauri::State<'_, SharedState>,
) -> Result<Value, String> {
    let paths = tauri::async_runtime::spawn_blocking(|| {
        pick_open_files_dialog(
            "选择 Live2D / BongoCat 模型压缩包 (.zip)",
            "模型压缩包 (ZIP)|*.zip",
            false,
        )
    })
    .await
    .unwrap_or_default();
    let Some(zip_path) = paths.into_iter().next() else {
        return Ok(json!({ "ok": false, "canceled": true }));
    };
    let req_body = json!({ "zip_path": zip_path }).to_string();
    let resp = tauri::async_runtime::spawn_blocking(move || {
        http_post_json(BACKEND_ADDR, "/api/skins/import", &req_body, 15000)
    })
    .await
    .ok()
    .and_then(|r| r.ok());
    let Some((200, body)) = resp else {
        return Ok(json!({ "ok": false, "error": "导入接口未响应" }));
    };
    let Ok(data) = serde_json::from_str::<Value>(&body) else {
        return Ok(json!({ "ok": false, "error": "返回格式错误" }));
    };
    if data.get("ok").and_then(|v| v.as_bool()) != Some(true) {
        return Ok(json!({
            "ok": false,
            "error": data.get("error").and_then(|v| v.as_str()).unwrap_or("导入失败")
        }));
    }
    let active_id = data
        .get("skin")
        .and_then(|s| s.get("id"))
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let skins = data.get("skins").cloned().unwrap_or_else(|| json!([]));
    if let Ok(mut st) = state.lock() {
        st.available_skins = skins.clone();
        st.available_skins_count = skins.as_array().map(|a| a.len()).unwrap_or(0);
        if !active_id.is_empty() {
            st.active_skin_id = active_id.clone();
            if let Some(obj) = st.prefs.as_object_mut() {
                obj.insert("skinId".to_string(), json!(active_id));
            }
            save_stage1_prefs(&st.stage1_prefs_path, &st.prefs);
        }
    }
    let _ = app.emit_to(
        "main",
        "skins-reloaded",
        json!({ "skins": skins, "activeSkinId": active_id }),
    );
    if !active_id.is_empty() {
        let _ = app.emit_to("main", "skin-changed", json!(active_id));
    }
    Ok(data)
}
