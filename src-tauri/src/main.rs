#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod stage2_cmds;
mod win32_ops;

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use stage2_cmds::CharRect;
use std::collections::{HashMap, HashSet};
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::PathBuf;
use std::sync::{mpsc, Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tauri::menu::{Menu, MenuItem, PredefinedMenuItem, Submenu};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{
    AppHandle, Emitter, LogicalPosition, LogicalSize, Manager, PhysicalPosition, PhysicalSize,
    Position, Size, WindowEvent,
};
use win32_ops::{
    current_process_rss_mb, enforce_z_order, get_cursor_pos_phys, get_win_rect_phys,
    hide_frameless, set_click_through, set_topmost, show_frameless, spawn_alt_q_hotkey,
    strip_native_frame, OVERLAY_Z_ORDER,
};

#[cfg(windows)]
use win32_ops::get_hwnd;
#[cfg(windows)]
use windows_sys::Win32::UI::WindowsAndMessaging::{SetWindowPos, SWP_NOACTIVATE, SWP_NOZORDER};

const BASE_CHIBI_W: f64 = 380.0;
const BASE_CHIBI_H: f64 = 398.0;
const BASE_CHIBI_MODEL_H: f64 = 282.0;
const BASE_FULL_W: f64 = 480.0;
const BASE_FULL_H: f64 = 642.0;
const BASE_FULL_MODEL_H: f64 = 507.0;

#[derive(Debug, Clone, Serialize, Deserialize)]
struct DockBtn {
    id: String,
    x: f64,
    y: f64,
}

#[derive(Debug, Clone)]
pub struct DragOrigin {
    pub cursor_x: i32,
    pub cursor_y: i32,
    pub win_x: i32,
    pub win_y: i32,
    pub phys_w: i32,
    pub phys_h: i32,
}

#[derive(Debug)]
pub struct AppStateData {
    pub stage1_prefs_path: PathBuf,
    pub log_path: PathBuf,
    pub metrics_path: PathBuf,
    pub prefs: Value,
    pub locked_w: f64,
    pub locked_h: f64,
    pub main_ignore_mouse: bool,
    pub dock_ignore_mouse: bool,
    pub bubble_ignore_mouse: bool,
    pub bg_tasks_ignore_mouse: bool,
    pub dock_hovering: bool,
    pub bubble_hovering: bool,
    pub trace_enabled: bool,
    pub debug_trace_count: u32,
    pub dock_hide_seq: u64,
    pub bubble_hide_seq: u64,
    dock_last_buttons: Vec<DockBtn>,
    pub dock_last_scale: f64,
    pub dock_last_bounds: Option<(i32, i32, i32, i32)>,
    pub drag_origin: Option<DragOrigin>,
    pub kb_drag_origin: Option<DragOrigin>,
    pub char_rect: Option<CharRect>,
    pub started_at: Instant,
    pub available_skins: Value,
    pub available_skins_count: usize,
    pub active_skin_id: String,
    pub model_expressions: Value,
    pub ws_online: bool,
    pub chat_drawer_open: bool,
    pub chat_extra_height: f64,
    pub screenshot_tx: Option<mpsc::Sender<Value>>,
    pub lazy_ready: HashSet<String>,
    pub pending_lazy_emits: HashMap<String, Vec<(String, Value)>>,
}

pub type SharedState = Arc<Mutex<AppStateData>>;

fn now_ts() -> String {
    let secs = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs();
    let h = (secs / 3600 + 8) % 24;
    let m = (secs / 60) % 60;
    let s = secs % 60;
    format!("{h:02}:{m:02}:{s:02}")
}

fn append_line(path: &PathBuf, line: &str) {
    if let Some(parent) = path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    if let Ok(mut f) = OpenOptions::new().create(true).append(true).open(path) {
        let _ = writeln!(f, "{} {}", now_ts(), line);
    }
}

fn resolve_project_root() -> PathBuf {
    if let Ok(exe) = std::env::current_exe() {
        if let Some(p) = exe.parent() {
            if p.join("sync_ui.ps1").exists() {
                return p.to_path_buf();
            }
            if let Some(p2) = p.parent().and_then(|x| x.parent()).and_then(|x| x.parent()) {
                if p2.join("ui").exists() || p2.join("src-tauri").exists() {
                    return p2.to_path_buf();
                }
            }
        }
    }
    std::env::current_dir().unwrap_or_else(|_| PathBuf::from("."))
}

fn default_prefs() -> Value {
    json!({
        "mode": "full",
        "skinId": "hajimi-official",
        "scale": 1.0,
        "gazeMode": "smart",
        "idleExprMode": "calm",
        "touchNotifyAI": true,
        "showVoiceDockIcon": false,
        "touchComboGapMs": 1000,
        "alwaysOnTop": true,
        "chatMode": "normal",
        "scaleVersion": 4,
        "font": {
            "activeId": "yozai",
            "savedFonts": [],
            "sharpness": 45
        },
        "brain": {
            "permissionMode": "full",
            "modelTier": "auto"
        },
        "windowPos": Value::Null
    })
}

fn load_safe_prefs(root: &PathBuf, stage1_prefs_path: &PathBuf) -> Value {
    let mut base = default_prefs();

    // Read-only visual whitelist from live HajimiPet/data/user_prefs.json.
    // Sensitive fields are intentionally NEVER read or copied.
    let live_prefs_path = root
        .parent()
        .map(|p| p.join("HajimiPet").join("data").join("user_prefs.json"));
    if let Some(path) = live_prefs_path {
        if let Ok(raw) = fs::read_to_string(&path) {
            if let Ok(parsed) = serde_json::from_str::<Value>(&raw) {
                copy_visual_whitelist(&mut base, &parsed);
            }
        }
    }

    if let Ok(raw) = fs::read_to_string(stage1_prefs_path) {
        if let Ok(parsed) = serde_json::from_str::<Value>(&raw) {
            copy_visual_whitelist(&mut base, &parsed);
        }
    }
    base
}

fn copy_visual_whitelist(dst: &mut Value, src: &Value) {
    let Some(dst_obj) = dst.as_object_mut() else {
        return;
    };
    let Some(src_obj) = src.as_object() else {
        return;
    };
    for key in [
        "skinId",
        "scale",
        "gazeMode",
        "idleExprMode",
        "touchNotifyAI",
        "showVoiceDockIcon",
        "touchComboGapMs",
        "alwaysOnTop",
        "chatMode",
        "scaleVersion",
        "windowPos",
        "inputHub",
        "monitor",
        "prompts",
        "studio",
        "memory",
        "tasks",
        "journal",
    ] {
        if let Some(val) = src_obj.get(key) {
            dst_obj.insert(key.to_string(), val.clone());
        }
    }
    if let Some(font) = src_obj.get("font").and_then(|v| v.as_object()) {
        let active_id = font
            .get("activeId")
            .and_then(|v| v.as_str())
            .unwrap_or("yozai");
        let sharpness = font
            .get("sharpness")
            .and_then(|v| v.as_f64())
            .unwrap_or(45.0)
            .clamp(0.0, 100.0)
            .round() as i64;
        dst_obj.insert(
            "font".to_string(),
            json!({
                "activeId": active_id,
                "savedFonts": [],
                "sharpness": sharpness
            }),
        );
    }
    dst_obj.insert("mode".to_string(), json!("full"));
}

pub fn save_stage1_prefs(path: &PathBuf, prefs: &Value) {
    if let Some(parent) = path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    let tmp = path.with_extension("json.tmp");
    if let Ok(content) = serde_json::to_string_pretty(prefs) {
        if fs::write(&tmp, content).is_ok() {
            let _ = fs::rename(&tmp, path);
        }
    }
}

pub fn get_dynamic_canvas_size(mode: &str, scale: f64) -> (f64, f64) {
    let s = scale.clamp(0.5, 1.5);
    if mode == "chibi" {
        let w = BASE_CHIBI_W.max((BASE_CHIBI_W * s * 0.96).max(BASE_CHIBI_W).round());
        let h = BASE_CHIBI_H.max((BASE_CHIBI_MODEL_H * s + 116.0).round());
        (w, h)
    } else {
        let w = BASE_FULL_W.max((BASE_FULL_W * (s * 0.96).max(1.0)).round());
        let h = BASE_FULL_H.max((BASE_FULL_MODEL_H * s + 135.0).round());
        (w, h)
    }
}

pub fn get_bottom_right_logical(app: &AppHandle, win_w: f64, win_h: f64) -> (f64, f64) {
    if let Ok(Some(mon)) = app.primary_monitor() {
        let sf = mon.scale_factor();
        let wa = mon.work_area();
        let wa_x = wa.position.x as f64 / sf;
        let wa_y = wa.position.y as f64 / sf;
        let wa_w = wa.size.width as f64 / sf;
        let wa_h = wa.size.height as f64 / sf;
        return (wa_x + wa_w - win_w - 28.0, wa_y + wa_h - win_h);
    }
    (1100.0, 260.0)
}

pub fn clamp_logical_pos(app: &AppHandle, x: f64, y: f64, win_w: f64, win_h: f64) -> (f64, f64) {
    if let Ok(Some(mon)) = app.primary_monitor() {
        let sf = mon.scale_factor();
        let wa = mon.work_area();
        let wa_x = wa.position.x as f64 / sf;
        let wa_y = wa.position.y as f64 / sf;
        let wa_w = wa.size.width as f64 / sf;
        let wa_h = wa.size.height as f64 / sf;
        let cx = x.clamp(wa_x - win_w * 0.4, wa_x + wa_w - win_w * 0.4);
        let cy = y.clamp(wa_y - win_h * 0.2, wa_y + wa_h - win_h * 0.35);
        return (cx.round(), cy.round());
    }
    (x.round(), y.round())
}

pub fn broadcast_settings(app: &AppHandle, prefs: &Value) {
    for label in [
        "main",
        "dock",
        "bg-tasks",
        "bubble",
        "chat",
        "soft-keyboard",
        "menu",
        "monitor",
        "prompts",
        "tasks",
        "memory",
        "journal",
        "input-settings",
        "studio",
    ] {
        if app.get_webview_window(label).is_some() {
            let _ = app.emit_to(label, "settings-updated", prefs.clone());
        }
    }
}

pub fn apply_scale(app: &AppHandle, state: &SharedState, new_scale: f64) {
    let s = new_scale.clamp(0.5, 1.5);
    let (new_w, new_h, pos_x, pos_y, prefs_clone) = {
        let mut st = match state.lock() {
            Ok(g) => g,
            Err(_) => return,
        };
        let old_w = st.locked_w;
        let old_h = st.locked_h;
        let mode = st
            .prefs
            .get("mode")
            .and_then(|v| v.as_str())
            .unwrap_or("full");
        let (nw, nh) = get_dynamic_canvas_size(mode, s);

        let (mut cx, mut cy) = if let Some(win) = app.get_webview_window("main") {
            let sf = win.scale_factor().unwrap_or(1.0);
            let op = win
                .outer_position()
                .unwrap_or(PhysicalPosition { x: 0, y: 0 });
            let lx = op.x as f64 / sf;
            let ly = op.y as f64 / sf;
            (lx + (old_w - nw) * 0.5, ly + (old_h - nh))
        } else {
            get_bottom_right_logical(app, nw, nh)
        };
        let clamped = clamp_logical_pos(app, cx, cy, nw, nh);
        cx = clamped.0;
        cy = clamped.1;

        st.locked_w = nw;
        st.locked_h = nh;
        if let Some(obj) = st.prefs.as_object_mut() {
            obj.insert("scale".to_string(), json!(s));
            obj.insert("windowPos".to_string(), json!({ "x": cx, "y": cy }));
        }
        save_stage1_prefs(&st.stage1_prefs_path, &st.prefs);
        (nw, nh, cx, cy, st.prefs.clone())
    };

    if let Some(main_win) = app.get_webview_window("main") {
        let _ = main_win.set_size(Size::Logical(LogicalSize::new(new_w, new_h)));
        let _ = main_win.set_position(Position::Logical(LogicalPosition::new(pos_x, pos_y)));
    }
    broadcast_settings(app, &prefs_clone);
}

#[tauri::command]
fn get_initial_state(state: tauri::State<'_, SharedState>) -> Value {
    let st = match state.lock() {
        Ok(g) => g,
        Err(_) => return default_prefs(),
    };
    let mut out = st.prefs.clone();
    if let Some(obj) = out.as_object_mut() {
        obj.insert(
            "modes".to_string(),
            json!({
                "chibi": { "canvasW": 380, "canvasH": 398, "baseW": 262, "baseH": 282, "label": "Q版小桌宠" },
                "full": { "canvasW": 480, "canvasH": 642, "baseW": 352, "baseH": 507, "label": "精致立绘版" }
            }),
        );
    }
    out
}

#[tauri::command]
fn set_ignore_mouse(app: AppHandle, state: tauri::State<'_, SharedState>, ignore: bool) {
    let should_apply = {
        let mut st = match state.lock() {
            Ok(g) => g,
            Err(_) => return,
        };
        if st.main_ignore_mouse == ignore {
            return;
        }
        st.main_ignore_mouse = ignore;
        if st.trace_enabled && st.debug_trace_count < 80 {
            st.debug_trace_count += 1;
            let cursor_info = {
                #[cfg(windows)]
                {
                    if let (Some((px, py)), Some(main_win)) =
                        (get_cursor_pos_phys(), app.get_webview_window("main"))
                    {
                        if let Some((wx, wy, ww, wh)) = get_win_rect_phys(&main_win) {
                            let sf = main_win.scale_factor().unwrap_or(1.0);
                            format!(
                                "cursor=({:.0},{:.0}) win={}x{} sf={:.2}",
                                (px - wx) as f64 / sf,
                                (py - wy) as f64 / sf,
                                ww,
                                wh,
                                sf
                            )
                        } else {
                            "win=none".to_string()
                        }
                    } else {
                        "cursor=none".to_string()
                    }
                }
                #[cfg(not(windows))]
                {
                    String::new()
                }
            };
            append_line(
                &st.log_path,
                &format!("[TRACE_IGNORE] -> {ignore} {cursor_info}"),
            );
        }
        true
    };
    if should_apply {
        if let Some(win) = app.get_webview_window("main") {
            set_click_through(&win, ignore);
        }
    }
}

#[tauri::command]
fn set_dock_interactive(app: AppHandle, state: tauri::State<'_, SharedState>, interactive: bool) {
    let ignore = !interactive;
    if let Ok(mut st) = state.lock() {
        if st.dock_ignore_mouse == ignore {
            return;
        }
        st.dock_ignore_mouse = ignore;
    }
    if let Some(win) = app.get_webview_window("dock") {
        set_click_through(&win, ignore);
    }
}

#[tauri::command]
fn drag_start(app: AppHandle, state: tauri::State<'_, SharedState>) {
    #[cfg(windows)]
    {
        hide_dock_internal(&app, state.inner(), true);
        if let Some(win) = app.get_webview_window("main") {
            if let (Some((cx, cy)), Some((wx, wy, ww, wh))) =
                (get_cursor_pos_phys(), get_win_rect_phys(&win))
            {
                if let Ok(mut st) = state.lock() {
                    st.drag_origin = Some(DragOrigin {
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
fn drag_move(app: AppHandle, state: tauri::State<'_, SharedState>) {
    #[cfg(windows)]
    {
        let origin = state.lock().ok().and_then(|st| st.drag_origin.clone());
        let Some(orig) = origin else {
            return;
        };
        let Some((cx, cy)) = get_cursor_pos_phys() else {
            return;
        };
        let nx = orig.win_x + (cx - orig.cursor_x);
        let ny = orig.win_y + (cy - orig.cursor_y);
        if let Some(win) = app.get_webview_window("main") {
            if let Some(hwnd) = get_hwnd(&win) {
                unsafe {
                    SetWindowPos(
                        hwnd,
                        std::ptr::null_mut(),
                        nx,
                        ny,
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
fn drag_end(app: AppHandle, state: tauri::State<'_, SharedState>) {
    let always_on_top = {
        let mut st = match state.lock() {
            Ok(g) => g,
            Err(_) => return,
        };
        st.drag_origin = None;
        let aot = st
            .prefs
            .get("alwaysOnTop")
            .and_then(|v| v.as_bool())
            .unwrap_or(true);
        if let Some(win) = app.get_webview_window("main") {
            if let Ok(pos) = win.outer_position() {
                let sf = win.scale_factor().unwrap_or(1.0);
                let lx = (pos.x as f64 / sf).round();
                let ly = (pos.y as f64 / sf).round();
                if let Some(obj) = st.prefs.as_object_mut() {
                    obj.insert("windowPos".to_string(), json!({ "x": lx, "y": ly }));
                }
                save_stage1_prefs(&st.stage1_prefs_path, &st.prefs);
            }
        }
        aot
    };
    enforce_z_order(&app, always_on_top, OVERLAY_Z_ORDER);
}

pub fn hide_dock_internal(app: &AppHandle, state: &SharedState, immediate: bool) {
    let seq = {
        let mut st = match state.lock() {
            Ok(g) => g,
            Err(_) => return,
        };
        st.dock_hide_seq = st.dock_hide_seq.wrapping_add(1);
        if immediate {
            st.dock_hovering = false;
        }
        st.dock_hide_seq
    };

    if immediate {
        if let Some(dock_win) = app.get_webview_window("dock") {
            set_click_through(&dock_win, true);
            let _ = app.emit_to(
                "dock",
                "action-dock-state",
                json!({ "visible": false, "resetInteractive": true }),
            );
            hide_frameless(&dock_win);
        }
        if let Ok(mut st) = state.lock() {
            st.dock_ignore_mouse = true;
        }
        let _ = app.emit_to("main", "dock-visibility-changed", false);
        return;
    }

    let app_c = app.clone();
    let state_c = state.clone();
    thread::spawn(move || {
        thread::sleep(Duration::from_millis(340));
        let should_hide = {
            let st = match state_c.lock() {
                Ok(g) => g,
                Err(_) => return,
            };
            if st.dock_hide_seq != seq || st.dock_hovering {
                return;
            }
            #[cfg(windows)]
            {
                if let (Some((cx, cy)), Some(bounds)) = (get_cursor_pos_phys(), st.dock_last_bounds)
                {
                    let pad = 12;
                    if cx >= bounds.0 - pad
                        && cx <= bounds.0 + bounds.2 + pad
                        && cy >= bounds.1 - pad
                        && cy <= bounds.1 + bounds.3 + pad
                    {
                        return;
                    }
                }
            }
            true
        };
        if should_hide {
            if let Some(dock_win) = app_c.get_webview_window("dock") {
                set_click_through(&dock_win, true);
                let _ = app_c.emit_to(
                    "dock",
                    "action-dock-state",
                    json!({ "visible": false, "resetInteractive": true }),
                );
                hide_frameless(&dock_win);
            }
            if let Ok(mut st) = state_c.lock() {
                st.dock_ignore_mouse = true;
            }
            let _ = app_c.emit_to("main", "dock-visibility-changed", false);
        }
    });
}

#[tauri::command]
fn sync_action_dock(app: AppHandle, state: tauri::State<'_, SharedState>, payload: Value) {
    let visible_flag = payload.get("visible").and_then(|v| v.as_bool());
    if visible_flag == Some(false) {
        let immediate = payload
            .get("immediate")
            .and_then(|v| v.as_bool())
            .unwrap_or(false);
        hide_dock_internal(&app, state.inner(), immediate);
        return;
    }

    let Some(main_win) = app.get_webview_window("main") else {
        return;
    };
    let Some(dock_win) = app.get_webview_window("dock") else {
        return;
    };

    let sf = main_win.scale_factor().unwrap_or(1.0);
    let main_pos_phys = main_win
        .outer_position()
        .unwrap_or(PhysicalPosition { x: 0, y: 0 });
    let mb_x = main_pos_phys.x as f64 / sf;
    let mb_y = main_pos_phys.y as f64 / sf;

    let (pts, s, show_voice, aot, is_dragging) = {
        let mut st = match state.lock() {
            Ok(g) => g,
            Err(_) => return,
        };
        if let Some(btns) = payload.get("buttons").and_then(|v| v.as_array()) {
            let parsed: Vec<DockBtn> = btns
                .iter()
                .filter_map(|b| {
                    Some(DockBtn {
                        id: b.get("id")?.as_str()?.to_string(),
                        x: b.get("x")?.as_f64()?,
                        y: b.get("y")?.as_f64()?,
                    })
                })
                .collect();
            if !parsed.is_empty() {
                st.dock_last_buttons = parsed;
            }
        }
        if let Some(sc) = payload.get("scale").and_then(|v| v.as_f64()) {
            if sc.is_finite() {
                st.dock_last_scale = sc;
            }
        }
        if visible_flag == Some(true) {
            st.dock_hide_seq = st.dock_hide_seq.wrapping_add(1);
        }
        let sv = st
            .prefs
            .get("showVoiceDockIcon")
            .and_then(|v| v.as_bool())
            .unwrap_or(false);
        let a = st
            .prefs
            .get("alwaysOnTop")
            .and_then(|v| v.as_bool())
            .unwrap_or(true);
        (
            st.dock_last_buttons.clone(),
            st.dock_last_scale,
            sv,
            a,
            st.drag_origin.is_some(),
        )
    };

    if is_dragging || pts.is_empty() {
        return;
    }

    let mut effective = pts;
    if show_voice && !effective.iter().any(|p| p.id == "voice") {
        let last = effective.last().unwrap().clone();
        let step_y = if effective.len() >= 2 {
            let prev = &effective[effective.len() - 2];
            ((last.y - prev.y).abs() + 4.0 * s).clamp(46.0 * s, 64.0 * s)
        } else {
            50.0 * s
        };
        effective.push(DockBtn {
            id: "voice".to_string(),
            x: last.x + (2.0 * s).round(),
            y: last.y + step_y,
        });
    }

    let (wa_x, wa_y, wa_w, wa_h) = if let Ok(Some(mon)) = main_win.current_monitor() {
        let msf = mon.scale_factor();
        let wa = mon.work_area();
        (
            wa.position.x as f64 / msf,
            wa.position.y as f64 / msf,
            wa.size.width as f64 / msf,
            wa.size.height as f64 / msf,
        )
    } else {
        (0.0, 0.0, 1920.0, 1040.0)
    };

    let mut min_x = f64::INFINITY;
    let mut min_y = f64::INFINITY;
    let mut max_x = f64::NEG_INFINITY;
    let mut max_y = f64::NEG_INFINITY;
    let mut voice_sy = f64::NEG_INFINITY;
    let screen_pts: Vec<(String, f64, f64)> = effective
        .into_iter()
        .map(|p| {
            let sx = mb_x + p.x;
            let sy = mb_y + p.y;
            min_x = min_x.min(sx);
            min_y = min_y.min(sy);
            max_x = max_x.max(sx);
            max_y = max_y.max(sy);
            if p.id == "voice" {
                voice_sy = sy;
            }
            (p.id, sx, sy)
        })
        .collect();

    let tip_room = (176.0 * s).round();
    let near_right = max_x + tip_room > wa_x + wa_w - 4.0;
    let tip_side = if near_right { "left" } else { "right" };
    let pad_left = if tip_side == "left" {
        (184.0 * s).round()
    } else {
        (30.0 * s).max((if show_voice { 44.0 } else { 30.0 } * s).round())
    };
    let pad_right = if tip_side == "right" {
        (184.0 * s).max((if show_voice { 52.0 } else { 34.0 } * s).round())
    } else {
        (if show_voice { 46.0 } else { 30.0 } * s).round()
    };
    let voice_menu_dir = if show_voice
        && voice_sy.is_finite()
        && voice_sy + (150.0 * s).round() > wa_y + wa_h - 6.0
    {
        "up"
    } else {
        "down"
    };
    let up_extra = if voice_menu_dir == "up" && voice_sy.is_finite() {
        0.0_f64.max((152.0 * s - (voice_sy - min_y)).round())
    } else {
        0.0
    };
    let pad_top = (32.0 * s).round() + up_extra;
    let pad_bottom = (if show_voice && voice_menu_dir == "down" {
        156.0
    } else {
        34.0
    } * s)
        .round();

    let win_w = ((max_x - min_x + pad_left + pad_right).round().max(110.0)).min(wa_w - 4.0);
    let win_h = ((max_y - min_y + pad_top + pad_bottom).round().max(96.0)).min(wa_h - 4.0);
    let win_x = ((min_x - pad_left).round()).clamp(wa_x + 2.0, wa_x + wa_w - win_w - 2.0);
    let win_y = ((min_y - pad_top).round()).clamp(wa_y + 2.0, wa_y + wa_h - win_h - 2.0);

    let px_x = (win_x * sf).round() as i32;
    let px_y = (win_y * sf).round() as i32;
    let px_w = (win_w * sf).round() as i32;
    let px_h = (win_h * sf).round() as i32;

    let bounds_changed = {
        let mut st = match state.lock() {
            Ok(g) => g,
            Err(_) => return,
        };
        let next = (px_x, px_y, px_w, px_h);
        if st.dock_last_bounds == Some(next) {
            false
        } else {
            st.dock_last_bounds = Some(next);
            true
        }
    };

    if bounds_changed {
        let _ = dock_win.set_size(Size::Physical(PhysicalSize::new(
            px_w.max(1) as u32,
            px_h.max(1) as u32,
        )));
        let _ = dock_win.set_position(Position::Physical(PhysicalPosition::new(px_x, px_y)));
    }

    let local_btns: Vec<Value> = screen_pts
        .into_iter()
        .map(|(id, sx, sy)| json!({ "id": id, "x": sx - win_x, "y": sy - win_y }))
        .collect();

    let was_visible = dock_win.is_visible().unwrap_or(false);
    if visible_flag == Some(true) && !was_visible {
        set_click_through(&dock_win, true);
        if let Ok(mut st) = state.lock() {
            st.dock_ignore_mouse = true;
        }
        set_topmost(&dock_win, aot);
        show_frameless(&dock_win, false);
        enforce_z_order(&app, aot, &OVERLAY_Z_ORDER[1..]);
    }

    let out_visible = if visible_flag == Some(true) {
        true
    } else {
        was_visible
    };
    let chat_open = app
        .get_webview_window("chat")
        .and_then(|w| w.is_visible().ok())
        .unwrap_or(false);
    let _ = app.emit_to(
        "dock",
        "action-dock-state",
        json!({
            "buttons": local_btns,
            "scale": s,
            "chatOpen": chat_open,
            "showVoiceDockIcon": show_voice,
            "tipSide": tip_side,
            "voiceMenuDir": voice_menu_dir,
            "visible": out_visible
        }),
    );
}

#[tauri::command]
fn dock_hover_state(app: AppHandle, state: tauri::State<'_, SharedState>, hovering: bool) {
    if let Ok(mut st) = state.lock() {
        st.dock_hovering = hovering;
        if hovering {
            st.dock_hide_seq = st.dock_hide_seq.wrapping_add(1);
        }
    }
    let _ = app.emit_to("main", "dock-hover-changed", hovering);
}

#[tauri::command]
fn dock_trigger_action(app: AppHandle, state: tauri::State<'_, SharedState>, action_id: String) {
    let app_c = app.clone();
    let state_c = state.inner().clone();
    thread::spawn(move || {
        stage2_cmds::open_dock_action_internal(&app_c, &state_c, &action_id);
    });
}

#[tauri::command]
fn set_touch_prop(app: AppHandle, prop_id: String) {
    let _ = app.emit_to("main", "touch-prop-changed", prop_id.clone());
    let _ = app.emit_to("dock", "touch-prop-changed", prop_id);
}

#[tauri::command]
fn sync_skins(state: tauri::State<'_, SharedState>, skins: Value, active_skin_id: String) {
    let count = skins.as_array().map(|a| a.len()).unwrap_or(0);
    if let Ok(mut st) = state.lock() {
        st.available_skins = skins;
        st.available_skins_count = count;
        st.active_skin_id = active_skin_id.clone();
        append_line(
            &st.log_path,
            &format!("[INFO] skins synced: count={count}, active={active_skin_id}"),
        );
    }
}

#[tauri::command]
fn log_frontend_metric(state: tauri::State<'_, SharedState>, kind: String, detail: String) {
    if let Ok(st) = state.lock() {
        let rss = current_process_rss_mb();
        append_line(
            &st.metrics_path,
            &format!("[{kind}] rust_rss={rss:.1}MB {detail}"),
        );
    }
}

#[tauri::command]
fn stage1_noop_log(state: tauri::State<'_, SharedState>, event: String) {
    if let Ok(st) = state.lock() {
        append_line(&st.log_path, &format!("[STAGE1] {event}"));
    }
}

#[cfg(windows)]
fn track_overlay_cursor(
    app: &AppHandle,
    label: &str,
    px: i32,
    py: i32,
    ignore_mouse: bool,
    last_in: &mut bool,
    always_check_visible: bool,
) {
    let Some(win) = app.get_webview_window(label) else {
        *last_in = false;
        return;
    };
    if always_check_visible && !win.is_visible().unwrap_or(false) {
        *last_in = false;
        return;
    }
    if let Some((wx, wy, ww, wh)) = get_win_rect_phys(&win) {
        let sf = win.scale_factor().unwrap_or(1.0);
        let in_win = px >= wx && px <= wx + ww && py >= wy && py <= wy + wh;
        let lx = (px - wx) as f64 / sf;
        let ly = (py - wy) as f64 / sf;

        if *last_in && !in_win {
            let _ = app.emit_to(
                label,
                "win32-cursor-leave",
                json!({ "clientX": lx, "clientY": ly, "screenX": px as f64 / sf, "screenY": py as f64 / sf }),
            );
        }
        *last_in = in_win;

        if ignore_mouse && in_win {
            let _ = app.emit_to(
                label,
                "win32-cursor",
                json!({
                    "clientX": lx,
                    "clientY": ly,
                    "screenX": px as f64 / sf,
                    "screenY": py as f64 / sf,
                    "inWindow": true
                }),
            );
        }
    }
}

fn spawn_cursor_bridge(app: AppHandle, state: SharedState) {
    thread::spawn(move || {
        let mut last_px: i32 = i32::MIN;
        let mut last_py: i32 = i32::MIN;
        let mut last_in_main = false;
        let mut last_in_dock = false;
        let mut last_in_bubble = false;
        let mut last_in_bg_tasks = false;
        let mut last_metric_at = Instant::now();

        loop {
            thread::sleep(Duration::from_millis(16));

            #[cfg(windows)]
            {
                let Some((px, py)) = get_cursor_pos_phys() else {
                    continue;
                };
                if px != last_px || py != last_py {
                    last_px = px;
                    last_py = py;

                    let (main_ignore, dock_ignore, bubble_ignore, bg_ignore, dragging) =
                        match state.lock() {
                            Ok(st) => (
                                st.main_ignore_mouse,
                                st.dock_ignore_mouse,
                                st.bubble_ignore_mouse,
                                st.bg_tasks_ignore_mouse,
                                st.drag_origin.is_some(),
                            ),
                            Err(_) => continue,
                        };

                    if dragging {
                        continue;
                    }

                    // Single source of truth for window enter/exit: Win32 GetCursorPos + GetWindowRect.
                    track_overlay_cursor(&app, "main", px, py, main_ignore, &mut last_in_main, false);
                    track_overlay_cursor(&app, "dock", px, py, dock_ignore, &mut last_in_dock, true);
                    track_overlay_cursor(
                        &app,
                        "bubble",
                        px,
                        py,
                        bubble_ignore,
                        &mut last_in_bubble,
                        true,
                    );
                    track_overlay_cursor(
                        &app,
                        "bg-tasks",
                        px,
                        py,
                        bg_ignore,
                        &mut last_in_bg_tasks,
                        true,
                    );
                }
            }

            if last_metric_at.elapsed() >= Duration::from_secs(10) {
                last_metric_at = Instant::now();
                if let Ok(st) = state.lock() {
                    let rss = current_process_rss_mb();
                    let up = st.started_at.elapsed().as_secs();
                    append_line(
                        &st.metrics_path,
                        &format!(
                            "[HEARTBEAT] uptime={up}s rust_rss={rss:.1}MB skin={}",
                            st.active_skin_id
                        ),
                    );
                }
            }
        }
    });
}

fn setup_tray(app: &AppHandle, state: SharedState) -> tauri::Result<()> {
    let toggle_chat = MenuItem::with_id(app, "toggle_chat", "快捷聊天 (Alt+Q)", true, None::<&str>)?;
    let toggle_aot = MenuItem::with_id(app, "toggle_aot", "切换始终置顶", true, None::<&str>)?;
    let reset_pos = MenuItem::with_id(app, "reset_pos", "重置位置到右下角", true, None::<&str>)?;

    let s80 = MenuItem::with_id(app, "scale_80", "缩放 80%", true, None::<&str>)?;
    let s100 = MenuItem::with_id(app, "scale_100", "缩放 100%（黄金基准）", true, None::<&str>)?;
    let s120 = MenuItem::with_id(app, "scale_120", "缩放 120%", true, None::<&str>)?;
    let scale_sub = Submenu::with_items(app, "调整大小", true, &[&s80, &s100, &s120])?;

    let g_smart = MenuItem::with_id(app, "gaze_smart", "视线：灵动", true, None::<&str>)?;
    let g_follow = MenuItem::with_id(app, "gaze_follow", "视线：专注跟随", true, None::<&str>)?;
    let g_free = MenuItem::with_id(app, "gaze_free", "视线：自由待机", true, None::<&str>)?;
    let gaze_sub = Submenu::with_items(app, "视线模式", true, &[&g_smart, &g_follow, &g_free])?;

    let snapshot = MenuItem::with_id(app, "snapshot_mem", "记录内存快照到日志", true, None::<&str>)?;
    let reload = MenuItem::with_id(app, "reload_main", "刷新人物画布", true, None::<&str>)?;
    let sep = PredefinedMenuItem::separator(app)?;
    let quit = MenuItem::with_id(app, "quit", "退出 HajimiPet-Tauri", true, None::<&str>)?;

    let menu = Menu::with_items(
        app,
        &[
            &toggle_chat,
            &toggle_aot,
            &reset_pos,
            &scale_sub,
            &gaze_sub,
            &snapshot,
            &reload,
            &sep,
            &quit,
        ],
    )?;

    let icon = tauri::image::Image::from_bytes(include_bytes!("../icons/icon.png"))?;
    let state_for_menu = state.clone();

    TrayIconBuilder::new()
        .icon(icon)
        .tooltip("哈基米桌宠 · Tauri v2 阶段2")
        .menu(&menu)
        .on_menu_event(move |app, event| match event.id().as_ref() {
            "toggle_chat" => {
                let app_c = app.clone();
                let st_c = state_for_menu.clone();
                thread::spawn(move || {
                    stage2_cmds::toggle_chat_internal(&app_c, &st_c, None);
                });
            }
            "toggle_aot" => {
                let (next_aot, prefs_clone) = {
                    let mut st = match state_for_menu.lock() {
                        Ok(g) => g,
                        Err(_) => return,
                    };
                    let cur = st
                        .prefs
                        .get("alwaysOnTop")
                        .and_then(|v| v.as_bool())
                        .unwrap_or(true);
                    let next = !cur;
                    if let Some(obj) = st.prefs.as_object_mut() {
                        obj.insert("alwaysOnTop".to_string(), json!(next));
                    }
                    save_stage1_prefs(&st.stage1_prefs_path, &st.prefs);
                    (next, st.prefs.clone())
                };
                for label in OVERLAY_Z_ORDER {
                    if let Some(w) = app.get_webview_window(label) {
                        set_topmost(&w, next_aot);
                    }
                }
                enforce_z_order(app, next_aot, OVERLAY_Z_ORDER);
                broadcast_settings(app, &prefs_clone);
            }
            "reset_pos" => {
                let (lw, lh) = match state_for_menu.lock() {
                    Ok(g) => (g.locked_w, g.locked_h),
                    Err(_) => return,
                };
                let (bx, by) = get_bottom_right_logical(app, lw, lh);
                if let Some(w) = app.get_webview_window("main") {
                    let _ = w.set_position(Position::Logical(LogicalPosition::new(bx, by)));
                }
                if let Ok(mut st) = state_for_menu.lock() {
                    if let Some(obj) = st.prefs.as_object_mut() {
                        obj.insert("windowPos".to_string(), json!({ "x": bx, "y": by }));
                    }
                    save_stage1_prefs(&st.stage1_prefs_path, &st.prefs);
                }
            }
            "scale_80" => apply_scale(app, &state_for_menu, 0.8),
            "scale_100" => apply_scale(app, &state_for_menu, 1.0),
            "scale_120" => apply_scale(app, &state_for_menu, 1.2),
            "gaze_smart" | "gaze_follow" | "gaze_free" => {
                let mode = event.id().as_ref().trim_start_matches("gaze_");
                let prefs_clone = {
                    let mut st = match state_for_menu.lock() {
                        Ok(g) => g,
                        Err(_) => return,
                    };
                    if let Some(obj) = st.prefs.as_object_mut() {
                        obj.insert("gazeMode".to_string(), json!(mode));
                    }
                    save_stage1_prefs(&st.stage1_prefs_path, &st.prefs);
                    st.prefs.clone()
                };
                broadcast_settings(app, &prefs_clone);
            }
            "snapshot_mem" => {
                if let Ok(st) = state_for_menu.lock() {
                    let rss = current_process_rss_mb();
                    append_line(
                        &st.metrics_path,
                        &format!(
                            "[MANUAL_SNAPSHOT] rust_rss={rss:.1}MB skin={}",
                            st.active_skin_id
                        ),
                    );
                }
            }
            "reload_main" => {
                if let Some(w) = app.get_webview_window("main") {
                    let _ = w.eval("window.location.reload();");
                }
            }
            "quit" => {
                app.exit(0);
            }
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                let app = tray.app_handle();
                if let Some(w) = app.get_webview_window("main") {
                    show_frameless(&w, true);
                    let _ = w.set_focus();
                }
            }
        })
        .build(app)?;

    Ok(())
}

fn main() {
    let root_dir = resolve_project_root();
    let stage1_prefs_path = root_dir.join("data").join("stage1_prefs.json");
    let log_path = root_dir.join("logs").join("stage1.log");
    let metrics_path = root_dir.join("logs").join("stage1_metrics.log");

    let prefs = load_safe_prefs(&root_dir, &stage1_prefs_path);
    let init_scale = prefs.get("scale").and_then(|v| v.as_f64()).unwrap_or(1.0);
    let (locked_w, locked_h) = get_dynamic_canvas_size("full", init_scale);
    let active_skin = prefs
        .get("skinId")
        .and_then(|v| v.as_str())
        .unwrap_or("hajimi-official")
        .to_string();

    append_line(
        &log_path,
        &format!(
            "=== HajimiPet-Tauri Stage 2 starting (scale={init_scale}, canvas={locked_w}x{locked_h}, skin={active_skin}) ==="
        ),
    );

    let trace_enabled = std::env::var("HAJIMI_TRACE")
        .map(|v| v == "1")
        .unwrap_or(false);

    let shared_state: SharedState = Arc::new(Mutex::new(AppStateData {
        stage1_prefs_path,
        log_path,
        metrics_path,
        prefs,
        locked_w,
        locked_h,
        main_ignore_mouse: true,
        dock_ignore_mouse: true,
        bubble_ignore_mouse: true,
        bg_tasks_ignore_mouse: true,
        dock_hovering: false,
        bubble_hovering: false,
        trace_enabled,
        debug_trace_count: 0,
        dock_hide_seq: 0,
        bubble_hide_seq: 0,
        dock_last_buttons: Vec::new(),
        dock_last_scale: 1.0,
        dock_last_bounds: None,
        drag_origin: None,
        kb_drag_origin: None,
        char_rect: None,
        started_at: Instant::now(),
        available_skins: json!([]),
        available_skins_count: 0,
        active_skin_id: active_skin,
        model_expressions: json!([]),
        ws_online: false,
        chat_drawer_open: false,
        chat_extra_height: 0.0,
        screenshot_tx: None,
        lazy_ready: HashSet::new(),
        pending_lazy_emits: HashMap::new(),
    }));

    let state_setup = shared_state.clone();

    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            if let Some(w) = app.get_webview_window("main") {
                show_frameless(&w, true);
                let _ = w.set_focus();
            }
        }))
        .manage(shared_state)
        .invoke_handler(tauri::generate_handler![
            // Stage 1 (13)
            get_initial_state,
            set_ignore_mouse,
            set_dock_interactive,
            drag_start,
            drag_move,
            drag_end,
            sync_action_dock,
            dock_hover_state,
            dock_trigger_action,
            set_touch_prop,
            sync_skins,
            log_frontend_metric,
            stage1_noop_log,
            // Char / Prefs / System (16)
            stage2_cmds::report_char_rect,
            stage2_cmds::open_context_menu,
            stage2_cmds::close_tray_menu,
            stage2_cmds::switch_mode,
            stage2_cmds::switch_skin,
            stage2_cmds::preview_scale,
            stage2_cmds::set_scale,
            stage2_cmds::set_gaze_mode,
            stage2_cmds::set_idle_expr_mode,
            stage2_cmds::set_touch_notify_ai,
            stage2_cmds::set_voice_dock_icon,
            stage2_cmds::set_touch_combo_gap,
            stage2_cmds::set_always_on_top,
            stage2_cmds::set_font,
            stage2_cmds::reset_position,
            stage2_cmds::quit_app,
            // Model Expressions (3)
            stage2_cmds::sync_model_expressions,
            stage2_cmds::toggle_model_expression,
            stage2_cmds::reset_model_expressions,
            // Brain / WS (6)
            stage2_cmds::set_brain_config,
            stage2_cmds::new_brain_session,
            stage2_cmds::open_agy_window,
            stage2_cmds::pet_life_signal,
            stage2_cmds::forward_chat_stream,
            stage2_cmds::report_ws_status,
            // Chat / SoftKB (14)
            stage2_cmds::toggle_chat_window,
            stage2_cmds::close_chat_window,
            stage2_cmds::chat_ui_ready,
            stage2_cmds::set_chat_drawer,
            stage2_cmds::set_chat_mode,
            stage2_cmds::set_chat_extra_height,
            stage2_cmds::send_chat_message,
            stage2_cmds::set_input_hub_prefs,
            stage2_cmds::toggle_soft_keyboard,
            stage2_cmds::close_soft_keyboard,
            stage2_cmds::soft_keyboard_action,
            stage2_cmds::soft_keyboard_drag_start,
            stage2_cmds::soft_keyboard_drag_move,
            stage2_cmds::soft_keyboard_drag_end,
            // Bubble / BgTasks / ImageViewer / Screenshot (11)
            stage2_cmds::show_bubble,
            stage2_cmds::close_bubble,
            stage2_cmds::bubble_hover,
            stage2_cmds::set_bubble_interactive,
            stage2_cmds::update_background_tasks,
            stage2_cmds::set_bg_tasks_interactive,
            stage2_cmds::activate_background_task,
            stage2_cmds::open_image_viewer,
            stage2_cmds::close_image_viewer,
            stage2_cmds::submit_screenshot_region,
            stage2_cmds::start_region_screenshot,
            // Workbenches (25)
            stage2_cmds::toggle_monitor_window,
            stage2_cmds::close_monitor_window,
            stage2_cmds::set_monitor_pinned,
            stage2_cmds::set_monitor_prefs,
            stage2_cmds::toggle_prompts_window,
            stage2_cmds::close_prompts_window,
            stage2_cmds::set_prompts_pinned,
            stage2_cmds::get_quick_prompts,
            stage2_cmds::save_quick_prompts,
            stage2_cmds::toggle_studio_window,
            stage2_cmds::close_studio_window,
            stage2_cmds::set_studio_pinned,
            stage2_cmds::toggle_memory_window,
            stage2_cmds::close_memory_window,
            stage2_cmds::set_memory_pinned,
            stage2_cmds::memory_recorded,
            stage2_cmds::toggle_tasks_window,
            stage2_cmds::close_tasks_window,
            stage2_cmds::set_tasks_pinned,
            stage2_cmds::toggle_journal_window,
            stage2_cmds::close_journal_window,
            stage2_cmds::set_journal_pinned,
            stage2_cmds::journal_alert,
            stage2_cmds::toggle_input_settings_window,
            stage2_cmds::close_input_settings_window,
            // Voice / Font (6)
            stage2_cmds::voice_speak_text,
            stage2_cmds::voice_play_url,
            stage2_cmds::voice_stop_speaking,
            stage2_cmds::voice_playback_state,
            stage2_cmds::voice_settings_changed,
            stage2_cmds::save_url_font,
            // Native / Dialog / Shell (7)
            stage2_cmds::open_logs_folder,
            stage2_cmds::copy_to_clipboard,
            stage2_cmds::read_from_clipboard,
            stage2_cmds::export_backup_file,
            stage2_cmds::pick_local_files,
            stage2_cmds::pick_local_font,
            stage2_cmds::import_skin_pack,
        ])
        .setup(move |app| {
            let handle = app.handle().clone();
            let (lw, lh, aot, saved_pos) = {
                let st = state_setup.lock().unwrap();
                let a = st
                    .prefs
                    .get("alwaysOnTop")
                    .and_then(|v| v.as_bool())
                    .unwrap_or(true);
                let sp = st
                    .prefs
                    .get("windowPos")
                    .and_then(|v| Some((v.get("x")?.as_f64()?, v.get("y")?.as_f64()?)));
                (st.locked_w, st.locked_h, a, sp)
            };

            if let Some(main_win) = app.get_webview_window("main") {
                let (x, y) = match saved_pos {
                    Some((sx, sy)) => clamp_logical_pos(&handle, sx - 60.0, sy, lw, lh),
                    None => get_bottom_right_logical(&handle, lw, lh),
                };
                let _ = main_win.set_size(Size::Logical(LogicalSize::new(lw, lh)));
                let _ = main_win.set_position(Position::Logical(LogicalPosition::new(x, y)));
                strip_native_frame(&main_win);
                set_topmost(&main_win, aot);
                set_click_through(&main_win, true);
                show_frameless(&main_win, false);
                enforce_z_order(&handle, aot, OVERLAY_Z_ORDER);

                let blur_handle = handle.clone();
                main_win.on_window_event(move |ev| {
                    if let WindowEvent::Focused(false) = ev {
                        let _ = blur_handle.emit_to("main", "window-blurred", ());
                    }
                });
            }

            if let Some(dock_win) = app.get_webview_window("dock") {
                strip_native_frame(&dock_win);
                set_topmost(&dock_win, aot);
                set_click_through(&dock_win, true);
            }

            let _ = setup_tray(&handle, state_setup.clone());
            spawn_cursor_bridge(handle.clone(), state_setup.clone());

            let hk_app = handle.clone();
            let hk_state = state_setup.clone();
            spawn_alt_q_hotkey(Arc::new(move || {
                stage2_cmds::toggle_chat_internal(&hk_app, &hk_state, None);
            }));

            if let Ok(st) = state_setup.lock() {
                let rss = current_process_rss_mb();
                append_line(
                    &st.metrics_path,
                    &format!(
                        "[BOOT] startup_ms={} rust_rss={rss:.1}MB",
                        st.started_at.elapsed().as_millis()
                    ),
                );
            }
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("HajimiPet-Tauri 启动失败");
}
