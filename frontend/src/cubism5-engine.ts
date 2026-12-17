import { CubismFramework, LogLevel, Option } from '../vendor/cubism-framework/src/live2dcubismframework';
import { CubismModelSettingJson } from '../vendor/cubism-framework/src/cubismmodelsettingjson';
import { CubismUserModel } from '../vendor/cubism-framework/src/model/cubismusermodel';
import { CubismMatrix44 } from '../vendor/cubism-framework/src/math/cubismmatrix44';
import { CubismMotion } from '../vendor/cubism-framework/src/motion/cubismmotion';
import { CubismMotionManager } from '../vendor/cubism-framework/src/motion/cubismmotionmanager';
import { CubismIdHandle } from '../vendor/cubism-framework/src/id/cubismid';

export interface BoundsRect {
  left: number;
  top: number;
  right: number;
  bottom: number;
  width: number;
  height: number;
}

export interface LoadModelOptions {
  extraIdleMotionUrl?: string;
}

function resolveRelativeUrl(baseUrl: string, relPath: string): string {
  try {
    return new URL(relPath, baseUrl).href;
  } catch {
    const idx = baseUrl.lastIndexOf('/');
    const dir = idx >= 0 ? baseUrl.slice(0, idx + 1) : '';
    return dir + relPath;
  }
}

function loadImage(url: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.crossOrigin = 'anonymous';
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error(`纹理加载失败: ${url}`));
    img.src = url;
  });
}

async function fetchArrayBuffer(url: string): Promise<ArrayBuffer> {
  const resp = await fetch(url);
  if (!resp.ok) {
    throw new Error(`资源请求失败 (${resp.status}): ${url}`);
  }
  return resp.arrayBuffer();
}

function isPowerOfTwo(v: number): boolean {
  return v > 0 && (v & (v - 1)) === 0;
}

class HajimiCubismModel extends CubismUserModel {
  private _gl: WebGLRenderingContext | WebGL2RenderingContext;
  private _isWebGL2: boolean;
  private _textures: WebGLTexture[] = [];
  private _paramHandleCache: Map<string, CubismIdHandle> = new Map();
  private _paramIndexCache: Map<string, number> = new Map();
  private _paramIds: string[] = [];
  private _paramDefaults: Map<string, number> = new Map();
  private _paramRanges: Map<string, { min: number; max: number; def: number }> = new Map();
  private _partNames: Map<string, string> = new Map();
  private _idleMotions: CubismMotion[] = [];
  private _motionGroups: Map<string, CubismMotion[]> = new Map();
  private _actionMotionManager: CubismMotionManager = new CubismMotionManager();
  private _actionMotionCache: Map<string, { motion: CubismMotion; paramIds: string[] }> = new Map();
  private _activeActionParamIds: string[] = [];
  private _activeActionHold = false;
  private _heldActionParams: Map<string, number> = new Map();
  private _eyeBlinkIds: CubismIdHandle[] = [];
  private _lipSyncIds: CubismIdHandle[] = [];
  private _physicsAccumulator = 0;
  private _physicsFps = 60;
  private _physicsEnabled = true;
  private _beforeUpdateCb: ((model: HajimiCubismModel, dtSec: number) => void) | null = null;

  private _mvpMatrix: CubismMatrix44 = new CubismMatrix44();
  private _canvasBounds: BoundsRect = { left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0 };
  private _displayBounds: BoundsRect = { left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0 };
  private _winW = 480;
  private _winH = 600;
  private _targetH = 450;
  private _pxPerUnit = 1;
  private _originX = 0;
  private _originY = 0;
  private _canvasW = 1;
  private _canvasH = 1;

  public constructor(gl: WebGLRenderingContext | WebGL2RenderingContext, isWebGL2: boolean) {
    super();
    this._gl = gl;
    this._isWebGL2 = isWebGL2;
  }

  public async loadFromUrl(modelUrl: string, options: LoadModelOptions = {}): Promise<void> {
    const settingBuf = await fetchArrayBuffer(modelUrl);
    const setting = new CubismModelSettingJson(settingBuf, settingBuf.byteLength);

    const mocFile = setting.getModelFileName();
    if (!mocFile) {
      throw new Error('model3.json 缺少 Moc 文件路径');
    }
    const mocBuf = await fetchArrayBuffer(resolveRelativeUrl(modelUrl, mocFile));
    this.loadModel(mocBuf, false);
    if (!this._model) {
      throw new Error('Cubism 5 Core 无法解析该 .moc3 模型');
    }

    // 读取画布逻辑尺寸与原点
    this._canvasW = this._model.getCanvasWidth() || 2.0;
    this._canvasH = this._model.getCanvasHeight() || 2.0;
    const ppu = this._model.getPixelsPerUnit() || 1000.0;
    const rawCore = (this._model as any)._model;
    if (rawCore && rawCore.canvasinfo) {
      this._originX = rawCore.canvasinfo.CanvasOriginX / ppu;
      this._originY = rawCore.canvasinfo.CanvasOriginY / ppu;
    } else {
      this._originX = this._canvasW * 0.5;
      this._originY = this._canvasH * 0.5;
    }

    // 缓存全部参数 ID、范围和默认值
    const idMgr = CubismFramework.getIdManager();
    const pCount = this._model.getParameterCount();
    for (let i = 0; i < pCount; i++) {
      const handle = this._model.getParameterId(i);
      const rawStr = handle.getString() as any;
      const idStr = typeof rawStr === 'string'
        ? rawStr
        : (rawStr && typeof rawStr.s === 'string' ? rawStr.s : String(rawStr || ''));
      if (!idStr) continue;
      const min = this._model.getParameterMinimumValue(i);
      const max = this._model.getParameterMaximumValue(i);
      const def = this._model.getParameterDefaultValue(i);
      this._paramIds.push(idStr);
      this._paramHandleCache.set(idStr, handle);
      this._paramIndexCache.set(idStr, i);
      this._paramDefaults.set(idStr, def);
      this._paramRanges.set(idStr, { min, max, def });
    }
    void idMgr;

    // 并行加载物理、姿态与纹理
    const tasks: Promise<void>[] = [];

    const physicsFile = setting.getPhysicsFileName();
    if (physicsFile) {
      tasks.push(
        fetchArrayBuffer(resolveRelativeUrl(modelUrl, physicsFile))
          .then((buf) => this.loadPhysics(buf, buf.byteLength))
          .catch(() => {})
      );
    }

    const poseFile = setting.getPoseFileName();
    if (poseFile) {
      tasks.push(
        fetchArrayBuffer(resolveRelativeUrl(modelUrl, poseFile))
          .then((buf) => this.loadPose(buf, buf.byteLength))
          .catch(() => {})
      );
    }

    // 加载 .cdi3.json（DisplayInfo）获取所有真实部件中文/英文名称，用于网格级精准部位识别
    this._partNames.clear();
    let displayInfoFile = '';
    try {
      const rawJson = JSON.parse(new TextDecoder('utf-8').decode(settingBuf));
      displayInfoFile = String((rawJson && rawJson.FileReferences && rawJson.FileReferences.DisplayInfo) || '');
    } catch (_e) {}
    if (displayInfoFile) {
      tasks.push(
        fetch(resolveRelativeUrl(modelUrl, displayInfoFile))
          .then((r) => (r.ok ? r.json() : null))
          .then((cdi) => {
            if (!cdi || !Array.isArray(cdi.Parts)) return;
            for (const p of cdi.Parts) {
              if (p && p.Id && p.Name) {
                this._partNames.set(String(p.Id), String(p.Name));
              }
            }
          })
          .catch(() => {})
      );
    }

    const texCount = setting.getTextureCount();
    const texImages: (HTMLImageElement | null)[] = new Array(texCount).fill(null);
    for (let i = 0; i < texCount; i++) {
      const texFile = setting.getTextureFileName(i);
      if (!texFile) continue;
      tasks.push(
        loadImage(resolveRelativeUrl(modelUrl, texFile)).then((img) => {
          texImages[i] = img;
        })
      );
    }

    // 读取 EyeBlink 与 LipSync 效果参数 ID 列表（CubismMotion.setEffectIds 必需）
    this._eyeBlinkIds = [];
    for (let i = 0; i < setting.getEyeBlinkParameterCount(); i++) {
      this._eyeBlinkIds.push(setting.getEyeBlinkParameterId(i));
    }
    this._lipSyncIds = [];
    for (let i = 0; i < setting.getLipSyncParameterCount(); i++) {
      this._lipSyncIds.push(setting.getLipSyncParameterId(i));
    }
    const eyeBlinkIds = this._eyeBlinkIds;
    const lipSyncIds = this._lipSyncIds;

    // 加载 model3.json 中声明的动作组（尤其是 Idle / Tap）
    const groupCount = setting.getMotionGroupCount();
    for (let g = 0; g < groupCount; g++) {
      const groupName = setting.getMotionGroupName(g);
      const mCount = setting.getMotionCount(groupName);
      const list: CubismMotion[] = [];
      this._motionGroups.set(groupName, list);
      for (let m = 0; m < mCount; m++) {
        const mFile = setting.getMotionFileName(groupName, m);
        if (!mFile) continue;
        tasks.push(
          fetchArrayBuffer(resolveRelativeUrl(modelUrl, mFile))
            .then((buf) => {
              const motion = this.loadMotion(buf, buf.byteLength, `${groupName}_${m}`, undefined, undefined, setting, groupName, m, false);
              if (motion) {
                motion.setEffectIds(eyeBlinkIds, lipSyncIds);
                list.push(motion);
                if (groupName.toLowerCase() === 'idle') {
                  motion.setLoop(true);
                  this._idleMotions.push(motion);
                }
              }
            })
            .catch(() => {})
        );
      }
    }

    // 加载额外扫描到的待机动作（例如 VTS 模型的 Animation/IDLE.motion3.json）
    if (options.extraIdleMotionUrl) {
      tasks.push(
        fetchArrayBuffer(options.extraIdleMotionUrl)
          .then((buf) => {
            const motion = this.loadMotion(buf, buf.byteLength, 'extra_idle', undefined, undefined, undefined, undefined, undefined, false);
            if (motion) {
              motion.setEffectIds(eyeBlinkIds, lipSyncIds);
              motion.setLoop(true);
              this._idleMotions.push(motion);
            }
          })
          .catch(() => {})
      );
    }

    await Promise.all(tasks);

    // 统计带遮罩的 drawable 数量，按需分配多张 512x512 遮罩缓冲（彻底杜绝 36 遮罩溢出黑块）
    let maskedDrawables = 0;
    const dCount = this._model.getDrawableCount();
    const maskCounts = this._model.getDrawableMaskCounts();
    for (let i = 0; i < dCount; i++) {
      if (maskCounts && maskCounts[i] > 0) maskedDrawables++;
    }
    const maskBufferCount = maskedDrawables > 0
      ? Math.max(4, Math.min(8, Math.ceil(maskedDrawables / 24)))
      : 1;

    const canvasW = this._gl.canvas.width || 480;
    const canvasH = this._gl.canvas.height || 600;
    this.createRenderer(canvasW, canvasH, maskBufferCount);
    const renderer = this.getRenderer();
    if (maskedDrawables > 0) {
      // 重度多遮罩模型（如大肥鱼 181 遮罩）使用 1024 高清遮罩缓冲，避免五官边缘发虚
      renderer.setClippingMaskBufferSize(maskedDrawables > 48 ? 1024 : 512);
    }
    renderer.startUp(this._gl);
    renderer.setIsPremultipliedAlpha(true);

    // 上传所有纹理到 WebGL 并绑定到渲染器
    for (let i = 0; i < texImages.length; i++) {
      const img = texImages[i];
      if (!img) continue;
      const glTex = this._createGlTexture(img);
      this._textures.push(glTex);
      renderer.bindTexture(i, glTex);
    }

    // 启动待机动作（如有）
    if (this._idleMotions.length > 0) {
      this._motionManager.startMotionPriority(this._idleMotions[0], false, 1);
    }

    // 初始更新一次以计算准确边界
    this._model.update();
    this.setInitialized(true);
  }

  private _createGlTexture(img: HTMLImageElement): WebGLTexture {
    const gl = this._gl;
    const tex = gl.createTexture();
    if (!tex) throw new Error('WebGL 创建纹理失败');

    gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, 1);
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, 0);

    const canMipmap = this._isWebGL2 || (isPowerOfTwo(img.width) && isPowerOfTwo(img.height));
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(
      gl.TEXTURE_2D,
      gl.TEXTURE_MIN_FILTER,
      canMipmap ? gl.LINEAR_MIPMAP_LINEAR : gl.LINEAR
    );
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);

    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, img);
    if (canMipmap) {
      gl.generateMipmap(gl.TEXTURE_2D);
    }
    // 开启各向异性过滤，提升 4096 高清贴图在桌面缩放下的线条锐度
    const anisoExt =
      gl.getExtension('EXT_texture_filter_anisotropic') ||
      gl.getExtension('WEBKIT_EXT_texture_filter_anisotropic') ||
      gl.getExtension('MOZ_EXT_texture_filter_anisotropic');
    if (anisoExt) {
      const maxAniso = gl.getParameter(anisoExt.MAX_TEXTURE_MAX_ANISOTROPY_EXT) || 4;
      gl.texParameterf(gl.TEXTURE_2D, anisoExt.TEXTURE_MAX_ANISOTROPY_EXT, Math.min(8, maxAniso));
    }
    gl.bindTexture(gl.TEXTURE_2D, null);
    return tex;
  }

  public getParameterIds(): string[] {
    return this._paramIds;
  }

  public getParameterDefaults(): Map<string, number> {
    return this._paramDefaults;
  }

  public getParameterRange(id: string): { min: number; max: number; def: number } | null {
    return this._paramRanges.get(id) || null;
  }

  public setParameterValueById(id: string, value: number, weight = 1.0): void {
    const idx = this._paramIndexCache.get(id);
    if (idx === undefined || !this._model) return;
    this._model.setParameterValueByIndex(idx, value, weight);
  }

  public addParameterValueById(id: string, value: number, weight = 1.0): void {
    const idx = this._paramIndexCache.get(id);
    if (idx === undefined || !this._model) return;
    this._model.addParameterValueByIndex(idx, value, weight);
  }

  public multiplyParameterValueById(id: string, value: number, weight = 1.0): void {
    const idx = this._paramIndexCache.get(id);
    if (idx === undefined || !this._model) return;
    this._model.multiplyParameterValueByIndex(idx, value, weight);
  }

  public getParameterValueById(id: string): number {
    const idx = this._paramIndexCache.get(id);
    if (idx === undefined || !this._model) return 0;
    return this._model.getParameterValueByIndex(idx);
  }

  public setBeforeUpdate(cb: ((model: HajimiCubismModel, dtSec: number) => void) | null): void {
    this._beforeUpdateCb = cb;
  }

  public playMotionGroup(groupName: string): void {
    const list = this._motionGroups.get(groupName);
    if (!list || list.length === 0) return;
    const motion = list[Math.floor(Math.random() * list.length)];
    if (motion) {
      this._motionManager.startMotionPriority(motion, false, 2);
    }
  }

  public configurePhysics(opts: { enabled?: boolean; fps?: number } = {}): void {
    if (typeof opts.enabled === 'boolean') this._physicsEnabled = opts.enabled;
    if (typeof opts.fps === 'number' && opts.fps >= 24 && opts.fps <= 120) {
      this._physicsFps = opts.fps;
    }
  }

  public async playTriggeredMotionUrl(url: string, holdLastFrame = true): Promise<boolean> {
    if (!url || !this._model) return false;
    try {
      let cached = this._actionMotionCache.get(url);
      if (!cached) {
        const buf = await fetchArrayBuffer(url);
        const paramIds: string[] = [];
        try {
          const text = new TextDecoder('utf-8').decode(buf);
          const parsed = JSON.parse(text);
          const curves = Array.isArray(parsed && parsed.Curves) ? parsed.Curves : [];
          for (const c of curves) {
            if (c && c.Target === 'Parameter' && typeof c.Id === 'string' && c.Id) {
              if (!paramIds.includes(c.Id)) paramIds.push(c.Id);
            }
          }
        } catch {}
        const motion = this.loadMotion(buf, buf.byteLength, `vts_act_${this._actionMotionCache.size}`, undefined, undefined, undefined, undefined, undefined, false);
        if (!motion) return false;
        motion.setEffectIds(this._eyeBlinkIds, this._lipSyncIds);
        motion.setLoop(false);
        cached = { motion, paramIds };
        this._actionMotionCache.set(url, cached);
      }
      // 播放新触发动作前，清除同组受影响参数的旧尾帧锁定
      for (const pid of cached.paramIds) {
        this._heldActionParams.delete(pid);
      }
      this._activeActionParamIds = cached.paramIds;
      this._activeActionHold = holdLastFrame;
      this._actionMotionManager.startMotionPriority(cached.motion, false, 3);
      return true;
    } catch {
      return false;
    }
  }

  public clearHeldActionParams(): void {
    this._heldActionParams.clear();
    this._activeActionParamIds = [];
    this._activeActionHold = false;
    this._actionMotionManager.stopAllMotions();
  }

  public fitToViewport(winW: number, winH: number, targetH: number): void {
    this._winW = Math.max(1, winW);
    this._winH = Math.max(1, winH);
    this._targetH = Math.max(80, targetH);

    const maxW = this._winW * 0.88;
    const pxPerUnit = Math.min(maxW / this._canvasW, this._targetH / this._canvasH);
    this._pxPerUnit = pxPerUnit;

    const rectW = this._canvasW * pxPerUnit;
    const rectH = this._canvasH * pxPerUnit;
    const rectLeft = (this._winW - 12 - rectW) / 2;
    const rectBottom = this._winH - 12;
    const rectTop = rectBottom - rectH;

    this._canvasBounds = {
      left: rectLeft,
      top: rectTop,
      right: rectLeft + rectW,
      bottom: rectBottom,
      width: rectW,
      height: rectH,
    };

    // 构造精确的模型单位 -> WebGL NDC 4x4 矩阵
    const scaleX = (2 * pxPerUnit) / this._winW;
    const scaleY = (2 * pxPerUnit) / this._winH;
    const tx = ((rectLeft + this._originX * pxPerUnit) * 2) / this._winW - 1;
    const ty = 1 - ((rectTop + this._originY * pxPerUnit) * 2) / this._winH;

    this._mvpMatrix.loadIdentity();
    const tr = this._mvpMatrix.getArray();
    tr[0] = scaleX;
    tr[5] = scaleY;
    tr[12] = tx;
    tr[13] = ty;

    this._recomputeDisplayBounds();
  }

  private _recomputeDisplayBounds(): void {
    if (!this._model) {
      this._displayBounds = { ...this._canvasBounds };
      return;
    }
    const dCount = this._model.getDrawableCount();
    let minX = Infinity;
    let maxX = -Infinity;
    let minY = Infinity;
    let maxY = -Infinity;

    for (let i = 0; i < dCount; i++) {
      if (this._model.getDrawableOpacity(i) <= 0.05) continue;
      const vCount = this._model.getDrawableVertexCount(i);
      if (vCount <= 0) continue;
      const verts = this._model.getDrawableVertexPositions(i);
      for (let v = 0; v < vCount; v++) {
        const vx = verts[v * 2];
        const vy = verts[v * 2 + 1];
        if (vx < minX) minX = vx;
        if (vx > maxX) maxX = vx;
        if (vy < minY) minY = vy;
        if (vy > maxY) maxY = vy;
      }
    }

    if (!isFinite(minX) || !isFinite(maxX) || !isFinite(minY) || !isFinite(maxY)) {
      this._displayBounds = { ...this._canvasBounds };
      return;
    }

    const cb = this._canvasBounds;
    const left = Math.max(cb.left, cb.left + (minX + this._originX) * this._pxPerUnit);
    const right = Math.min(cb.right, cb.left + (maxX + this._originX) * this._pxPerUnit);
    const top = Math.max(cb.top, cb.top + (this._originY - maxY) * this._pxPerUnit);
    const bottom = Math.min(cb.bottom, cb.top + (this._originY - minY) * this._pxPerUnit);

    if (right - left < 20 || bottom - top < 20) {
      this._displayBounds = { ...cb };
      return;
    }
    this._displayBounds = {
      left,
      top,
      right,
      bottom,
      width: right - left,
      height: bottom - top,
    };
  }

  public getCanvasBounds(): BoundsRect {
    return { ...this._canvasBounds };
  }

  public getDisplayBounds(): BoundsRect {
    return { ...this._displayBounds };
  }

  public hitTestPartAtClientPoint(clientX: number, clientY: number): {
    partId: string;
    partName: string;
    drawableId: string;
    localX: number;
    localY: number;
  } | null {
    if (!this._model || this._pxPerUnit <= 0) return null;
    const cb = this._canvasBounds;
    const mx = (clientX - cb.left) / this._pxPerUnit - this._originX;
    const my = this._originY - (clientY - cb.top) / this._pxPerUnit;

    const dCount = this._model.getDrawableCount();
    const orders = this._model.getRenderOrders ? this._model.getRenderOrders() : null;
    const candidates: { idx: number; order: number }[] = [];

    for (let i = 0; i < dCount; i++) {
      if (this._model.getDrawableOpacity(i) <= 0.05) continue;
      const vCount = this._model.getDrawableVertexCount(i);
      if (vCount < 3) continue;
      const verts = this._model.getDrawableVertexPositions(i);
      let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
      for (let v = 0; v < vCount; v++) {
        const vx = verts[v * 2];
        const vy = verts[v * 2 + 1];
        if (vx < minX) minX = vx;
        if (vx > maxX) maxX = vx;
        if (vy < minY) minY = vy;
        if (vy > maxY) maxY = vy;
      }
      if (mx < minX || mx > maxX || my < minY || my > maxY) continue;
      candidates.push({ idx: i, order: orders ? orders[i] : i });
    }
    if (candidates.length === 0) return null;
    // 按渲染顺序从最顶层往底层检测
    candidates.sort((a, b) => b.order - a.order);

    const REAL_PART_RE = /(呆毛|发饰|耳朵|前发|后发|侧发|头发|后脑勺|眼|眉|镜|鼻|嘴|口内|脸|脖子|领子|胸|肩|大臂|手臂|手|举手|竖食指|狗尾草|尾巴|腰|裙|蝴蝶结|腿|脚|鞋|袜)/;
    const IGNORE_OVERLAY_RE = /^(脸黑|脸红|> <眼|圈圈眼|爱心眼|屑屑眼|流泪|汗)$/;
    const extractIdStr = (handle: any): string => {
      if (!handle || typeof handle.getString !== 'function') return '';
      const raw = handle.getString();
      if (typeof raw === 'string') return raw;
      if (raw && typeof raw.s === 'string') return raw.s;
      return String(raw || '');
    };
    let fallbackHit: { partIdx: number; partId: string; partName: string; drawableId: string } | null = null;

    for (const c of candidates) {
      const idx = c.idx;
      const verts = this._model.getDrawableVertexPositions(idx);
      const indices = this._model.getDrawableVertexIndices(idx);
      if (!indices || indices.length < 3) continue;
      let hitTri = false;
      for (let t = 0; t + 2 < indices.length; t += 3) {
        const i0 = indices[t] * 2;
        const i1 = indices[t + 1] * 2;
        const i2 = indices[t + 2] * 2;
        const ax = verts[i0], ay = verts[i0 + 1];
        const bx = verts[i1], by = verts[i1 + 1];
        const cx = verts[i2], cy = verts[i2 + 1];
        const d1 = (mx - bx) * (ay - by) - (ax - bx) * (my - by);
        const d2 = (mx - cx) * (by - cy) - (bx - cx) * (my - cy);
        const d3 = (mx - ax) * (cy - ay) - (cx - ax) * (my - ay);
        const hasNeg = d1 < 0 || d2 < 0 || d3 < 0;
        const hasPos = d1 > 0 || d2 > 0 || d3 > 0;
        if (!(hasNeg && hasPos)) {
          hitTri = true;
          break;
        }
      }
      if (!hitTri) continue;

      const partIdx = this._model.getDrawableParentPartIndex(idx);
      let partId = '';
      let partName = '';
      if (partIdx >= 0) {
        partId = extractIdStr(this._model.getPartId(partIdx));
        partName = this._partNames.get(partId) || partId;
      }
      const drawableId = extractIdStr(this._model.getDrawableId(idx));

      if (partName && !IGNORE_OVERLAY_RE.test(partName) && REAL_PART_RE.test(partName)) {
        // 计算该 Part 所有可见网格的实时包围盒，返回归一化 localX / localY（0~1）
        let pMinX = Infinity, pMaxX = -Infinity, pMinY = Infinity, pMaxY = -Infinity;
        for (let j = 0; j < dCount; j++) {
          if (this._model.getDrawableParentPartIndex(j) !== partIdx) continue;
          if (this._model.getDrawableOpacity(j) <= 0.05) continue;
          const jv = this._model.getDrawableVertexPositions(j);
          const jvc = this._model.getDrawableVertexCount(j);
          for (let v = 0; v < jvc; v++) {
            const vx = jv[v * 2], vy = jv[v * 2 + 1];
            if (vx < pMinX) pMinX = vx;
            if (vx > pMaxX) pMaxX = vx;
            if (vy < pMinY) pMinY = vy;
            if (vy > pMaxY) pMaxY = vy;
          }
        }
        const localX = pMaxX > pMinX ? Math.max(0, Math.min(1, (mx - pMinX) / (pMaxX - pMinX))) : 0.5;
        const localY = pMaxY > pMinY ? Math.max(0, Math.min(1, (pMaxY - my) / (pMaxY - pMinY))) : 0.5;
        return { partId, partName, drawableId, localX, localY };
      }
      if (!fallbackHit) {
        fallbackHit = { partIdx, partId, partName, drawableId };
      }
    }

    if (fallbackHit) {
      return {
        partId: fallbackHit.partId,
        partName: fallbackHit.partName,
        drawableId: fallbackHit.drawableId,
        localX: 0.5,
        localY: 0.5,
      };
    }
    return null;
  }

  public updateAndDraw(dtSec: number, backingW: number, backingH: number): void {
    if (!this.isInitialized() || !this._model) return;
    const renderer = this.getRenderer();
    if (!renderer) return;

    const clampedDt = Math.min(Math.max(dtSec, 0.001), 0.1);

    this._model.loadParameters();
    if (this._idleMotions.length > 0 && this._motionManager.isFinished()) {
      this._motionManager.startMotionPriority(this._idleMotions[0], false, 1);
    }
    this._motionManager.updateMotion(this._model, clampedDt);

    // 应用已锁定的触发动作尾帧姿态（如抚胸手/竖手指/狗尾巴草切换后保持在目标姿态）
    if (this._heldActionParams.size > 0) {
      for (const [pid, val] of this._heldActionParams.entries()) {
        this.setParameterValueById(pid, val, 1.0);
      }
    }

    // 独立触发动作轨道（与 IDLE 待机轨道并行混合，互不打断）
    if (!this._actionMotionManager.isFinished()) {
      this._actionMotionManager.updateMotion(this._model, clampedDt);
      if (this._actionMotionManager.isFinished() && this._activeActionHold && this._activeActionParamIds.length > 0) {
        for (const pid of this._activeActionParamIds) {
          this._heldActionParams.set(pid, this.getParameterValueById(pid));
        }
        this._activeActionParamIds = [];
      }
    }

    this._model.saveParameters();

    if (this._beforeUpdateCb) {
      try {
        this._beforeUpdateCb(this, clampedDt);
      } catch (_e) {}
    }

    // 固定步长物理引擎（对齐 VTS 60fps 物理标定，消除高刷屏或帧率波动导致的物理发僵/发飘）
    if (this._physics && this._physicsEnabled) {
      const fixedStep = 1.0 / this._physicsFps;
      this._physicsAccumulator = Math.min(this._physicsAccumulator + clampedDt, fixedStep * 4);
      let steps = 0;
      while (this._physicsAccumulator >= fixedStep && steps < 4) {
        this._physics.evaluate(this._model, fixedStep);
        this._physicsAccumulator -= fixedStep;
        steps++;
      }
      if (steps === 0) {
        this._physics.evaluate(this._model, clampedDt);
        this._physicsAccumulator = 0;
      }
    }
    if (this._pose) {
      this._pose.updateParameters(this._model, clampedDt);
    }

    this._model.update();

    const gl = this._gl;
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    gl.viewport(0, 0, backingW, backingH);
    gl.clearColor(0.0, 0.0, 0.0, 0.0);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);

    renderer.setRenderState(null, [0, 0, backingW, backingH]);
    renderer.setMvpMatrix(this._mvpMatrix);
    renderer.drawModel('http://127.0.0.1:8765/assets/shaders/');
  }

  public override release(): void {
    this._beforeUpdateCb = null;
    for (const tex of this._textures) {
      try {
        this._gl.deleteTexture(tex);
      } catch {}
    }
    this._textures = [];
    this._idleMotions = [];
    this._motionGroups.clear();
    this._actionMotionCache.clear();
    this._heldActionParams.clear();
    this._activeActionParamIds = [];
    this._actionMotionManager.stopAllMotions();
    super.release();
  }
}

class HajimiCubism5EngineController {
  private _frameworkReady = false;
  private _canvas: HTMLCanvasElement | null = null;
  private _gl: WebGLRenderingContext | WebGL2RenderingContext | null = null;
  private _isWebGL2 = false;
  private _model: HajimiCubismModel | null = null;
  private _rafId: number | null = null;
  private _lastFrameTime = 0;
  private _paused = false;
  // 离屏低分 Alpha 命中掩码（96x120，约 11KB），彻底替代 mousemove 同步 gl.readPixels，杜绝 GPU 管线阻塞
  private _hitMaskW = 96;
  private _hitMaskH = 120;
  private _hitMaskCanvas: HTMLCanvasElement | null = null;
  private _hitMaskCtx: CanvasRenderingContext2D | null = null;
  private _hitMaskAlpha: Uint8Array | null = null;
  private _hitMaskDirty = true;
  private _lastHitMaskUpdate = 0;

  public init(canvas: HTMLCanvasElement): void {
    if (!this._frameworkReady) {
      const opt = new Option();
      opt.logFunction = (msg: string) => {
        if (msg && /error|fail/i.test(msg)) {
          console.warn('[Cubism5]', msg);
        }
      };
      opt.loggingLevel = LogLevel.LogLevel_Error;
      CubismFramework.startUp(opt);
      CubismFramework.initialize(1024 * 1024 * 64);
      this._frameworkReady = true;
    }

    if (this._canvas !== canvas || !this._gl) {
      this._canvas = canvas;
      const attrs: WebGLContextAttributes = {
        alpha: true,
        premultipliedAlpha: true,
        antialias: true,
        stencil: true,
        preserveDrawingBuffer: false,
      };
      const gl2 = canvas.getContext('webgl2', attrs);
      if (gl2) {
        this._gl = gl2;
        this._isWebGL2 = true;
      } else {
        const gl1 = canvas.getContext('webgl', attrs);
        if (!gl1) {
          throw new Error('当前环境无法创建 WebGL 上下文');
        }
        this._gl = gl1;
        this._isWebGL2 = false;
      }
    }

    this.resize(window.innerWidth, window.innerHeight);
    this._startLoop();
  }

  public resize(cssW: number, cssH: number): void {
    if (!this._canvas) return;
    const dpr = window.devicePixelRatio || 1;
    const backingW = Math.max(1, Math.round(cssW * dpr));
    const backingH = Math.max(1, Math.round(cssH * dpr));
    if (this._canvas.width !== backingW || this._canvas.height !== backingH) {
      this._canvas.width = backingW;
      this._canvas.height = backingH;
    }
    if (this._model) {
      this._model.setRenderTargetSize(backingW, backingH);
    }
    this._hitMaskDirty = true;
  }

  public setPaused(paused: boolean): void {
    this._paused = paused;
    if (paused) {
      this._hitMaskAlpha = null;
    }
    if (paused && this._gl && this._canvas) {
      this._gl.bindFramebuffer(this._gl.FRAMEBUFFER, null);
      this._gl.viewport(0, 0, this._canvas.width, this._canvas.height);
      this._gl.clearColor(0, 0, 0, 0);
      this._gl.clear(this._gl.COLOR_BUFFER_BIT);
    }
  }

  public unloadModel(): void {
    if (this._model) {
      this._model.release();
      this._model = null;
    }
    this._hitMaskAlpha = null;
    this._hitMaskDirty = true;
    if (this._gl && this._canvas) {
      this._gl.bindFramebuffer(this._gl.FRAMEBUFFER, null);
      this._gl.viewport(0, 0, this._canvas.width, this._canvas.height);
      this._gl.clearColor(0, 0, 0, 0);
      this._gl.clear(this._gl.COLOR_BUFFER_BIT);
    }
  }

  public async loadModel(modelUrl: string, options: LoadModelOptions = {}): Promise<HajimiCubismModel> {
    if (!this._gl || !this._canvas) {
      throw new Error('HajimiCubism5Engine 尚未初始化');
    }
    this.unloadModel();
    this._paused = false;

    const model = new HajimiCubismModel(this._gl, this._isWebGL2);
    await model.loadFromUrl(modelUrl, options);
    this._model = model;
    this._hitMaskDirty = true;
    this._lastHitMaskUpdate = 0;
    return model;
  }

  private _refreshHitMask(now: number): void {
    if (!this._canvas || this._canvas.width <= 0 || this._canvas.height <= 0) return;
    if (!this._hitMaskCanvas) {
      this._hitMaskCanvas = document.createElement('canvas');
      this._hitMaskCanvas.width = this._hitMaskW;
      this._hitMaskCanvas.height = this._hitMaskH;
      this._hitMaskCtx = this._hitMaskCanvas.getContext('2d', { willReadFrequently: true });
    }
    if (!this._hitMaskCtx) return;
    try {
      this._hitMaskCtx.clearRect(0, 0, this._hitMaskW, this._hitMaskH);
      this._hitMaskCtx.drawImage(this._canvas, 0, 0, this._hitMaskW, this._hitMaskH);
      const data = this._hitMaskCtx.getImageData(0, 0, this._hitMaskW, this._hitMaskH).data;
      if (!this._hitMaskAlpha || this._hitMaskAlpha.length !== this._hitMaskW * this._hitMaskH) {
        this._hitMaskAlpha = new Uint8Array(this._hitMaskW * this._hitMaskH);
      }
      for (let i = 0, j = 3; i < this._hitMaskAlpha.length; i++, j += 4) {
        this._hitMaskAlpha[i] = data[j];
      }
      this._hitMaskDirty = false;
      this._lastHitMaskUpdate = now;
    } catch {
      this._hitMaskDirty = false;
    }
  }

  public isPixelOpaqueAt(cssX: number, cssY: number): boolean {
    if (!this._canvas || !this._model || this._paused) return false;
    const cssW = window.innerWidth || 1;
    const cssH = window.innerHeight || 1;
    if (cssX < 0 || cssY < 0 || cssX >= cssW || cssY >= cssH) return false;

    const now = performance.now();
    if (!this._hitMaskAlpha || now - this._lastHitMaskUpdate >= 600) {
      this._hitMaskDirty = true;
    }
    if (!this._hitMaskAlpha) return true;

    const mx = Math.max(0, Math.min(this._hitMaskW - 1, Math.floor((cssX / cssW) * this._hitMaskW)));
    const my = Math.max(0, Math.min(this._hitMaskH - 1, Math.floor((cssY / cssH) * this._hitMaskH)));
    // 3x3 内存查表，零 GPU 同步等待，兼顾发丝边缘柔和命中
    for (let dy = -1; dy <= 1; dy++) {
      const y = my + dy;
      if (y < 0 || y >= this._hitMaskH) continue;
      const rowOff = y * this._hitMaskW;
      for (let dx = -1; dx <= 1; dx++) {
        const x = mx + dx;
        if (x < 0 || x >= this._hitMaskW) continue;
        if (this._hitMaskAlpha[rowOff + x] > 14) return true;
      }
    }
    return false;
  }

  private _startLoop(): void {
    if (this._rafId !== null) return;
    this._lastFrameTime = performance.now();
    const tick = (now: number) => {
      const dtSec = (now - this._lastFrameTime) / 1000;
      this._lastFrameTime = now;
      if (!this._paused && this._model && this._canvas) {
        this._model.updateAndDraw(dtSec, this._canvas.width, this._canvas.height);
        if (this._hitMaskDirty && (!this._hitMaskAlpha || now - this._lastHitMaskUpdate >= 450)) {
          this._refreshHitMask(now);
        }
      }
      this._rafId = requestAnimationFrame(tick);
    };
    this._rafId = requestAnimationFrame(tick);
  }
}

const engineInstance = new HajimiCubism5EngineController();
(window as any).HajimiCubism5Engine = engineInstance;
export default engineInstance;
