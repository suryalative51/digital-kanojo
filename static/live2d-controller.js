/**
 * Modular, Config-Driven Live2D Controller.
 * Reads active model path, default framing, expressions, and touch reactions
 * from /api/active-model (backed by character_config.py).
 */

// =========================================================================
// GAZE TRACKING & TOUCH HOLD-TO-DRAG TUNING
// =========================================================================
const LIVE2D_GAZE = {
  MOUSE_RESET_MS: 500, // Look back forward 0.5s after mouse stops moving
  TOUCH_RESET_MS: 800, // Look back forward 0.8s after finger lifts
  TOUCH_HOLD_TO_DRAG_MS: 600, // Hold 0.6s on Android before sliding moves the model
  DESKTOP_HOLD_TO_DRAG_MS: 0, // 0 = normal instant click-drag (set 600 to match Android)
  TOUCH_MOVE_THRESHOLD: 10, // px before a touch counts as sliding/headpatting
  DESKTOP_MOVE_THRESHOLD: 6, // px before a mouse click counts as dragging
  FACE_Y_RATIO: 0.25, // Approx eye height inside model bounds (0=top, 1=bottom)
  BOOST_FPS_ON_GAZE: true, // Smooth ACTIVE_FPS while turning (set false for lowest GPU)
};

// =========================================================================
// QUICK PERFORMANCE TUNING (Edit anytime & refresh the browser)
// On a 60 Hz laptop screen, 12 / 15 / 20 / 30 divide evenly into vsync.
// =========================================================================
const LIVE2D_PERF_STORAGE_KEY = "digital_kanojo_live2d_perf_v1";
const MASK_SIZE_STEPS = [128, 256, 512, 1024];

const LIVE2D_PERF_DEFAULTS = {
  ACTIVE_FPS: 24, // FPS while speaking, tapped, dragged, or changing expressions
  IDLE_FPS: 15, // Lower FPS while completely idle
  ACTIVITY_BOOST_MS: 4000, // Keep ACTIVE_FPS briefly after taps/expressions
  RENDER_RESOLUTION: 1.0, // 1.0 ignores Windows 125% scaling; lower = fewer GPU pixels
  ANTIALIAS: false, // false removes MSAA buffers
  LOW_POWER_GPU: true, // Hints browser/driver to use low-power rendering path
  DISABLE_MIPMAPS: true, // Saves texture VRAM & upload work
  CLIPPING_MASK_SIZE: 256, // Offscreen mask FBO px (128 / 256 / 512 / 1024)
  HIGH_PRECISION_MASK: false, // false avoids expensive high-precision mask passes
};

function sanitizeLive2DPerf(raw = {}) {
  const clampInt = (val, min, max, fallback) => {
    const n = Number(val);
    return Number.isFinite(n)
      ? Math.max(min, Math.min(max, Math.round(n)))
      : fallback;
  };
  const clampFloat = (val, min, max, fallback) => {
    const n = Number(val);
    return Number.isFinite(n)
      ? Math.round(Math.max(min, Math.min(max, n)) * 100) / 100
      : fallback;
  };
  const pickMaskSize = (val) => {
    const n = Number(val);
    if (!Number.isFinite(n)) return LIVE2D_PERF_DEFAULTS.CLIPPING_MASK_SIZE;
    let best = MASK_SIZE_STEPS[0];
    for (const step of MASK_SIZE_STEPS) {
      if (Math.abs(step - n) < Math.abs(best - n)) best = step;
    }
    return best;
  };

  const activeFps = clampInt(
    raw.ACTIVE_FPS,
    12,
    60,
    LIVE2D_PERF_DEFAULTS.ACTIVE_FPS
  );
  const idleFps = clampInt(
    raw.IDLE_FPS,
    5,
    activeFps,
    Math.min(LIVE2D_PERF_DEFAULTS.IDLE_FPS, activeFps)
  );

  return {
    ACTIVE_FPS: activeFps,
    IDLE_FPS: idleFps,
    ACTIVITY_BOOST_MS: clampInt(
      raw.ACTIVITY_BOOST_MS,
      500,
      15000,
      LIVE2D_PERF_DEFAULTS.ACTIVITY_BOOST_MS
    ),
    RENDER_RESOLUTION: clampFloat(
      raw.RENDER_RESOLUTION,
      0.5,
      1.5,
      LIVE2D_PERF_DEFAULTS.RENDER_RESOLUTION
    ),
    ANTIALIAS:
      typeof raw.ANTIALIAS === "boolean"
        ? raw.ANTIALIAS
        : LIVE2D_PERF_DEFAULTS.ANTIALIAS,
    LOW_POWER_GPU:
      typeof raw.LOW_POWER_GPU === "boolean"
        ? raw.LOW_POWER_GPU
        : LIVE2D_PERF_DEFAULTS.LOW_POWER_GPU,
    DISABLE_MIPMAPS:
      typeof raw.DISABLE_MIPMAPS === "boolean"
        ? raw.DISABLE_MIPMAPS
        : LIVE2D_PERF_DEFAULTS.DISABLE_MIPMAPS,
    CLIPPING_MASK_SIZE: pickMaskSize(raw.CLIPPING_MASK_SIZE),
    HIGH_PRECISION_MASK:
      typeof raw.HIGH_PRECISION_MASK === "boolean"
        ? raw.HIGH_PRECISION_MASK
        : LIVE2D_PERF_DEFAULTS.HIGH_PRECISION_MASK,
  };
}

function loadLive2DPerf() {
  try {
    const saved = localStorage.getItem(LIVE2D_PERF_STORAGE_KEY);
    if (!saved) return { ...LIVE2D_PERF_DEFAULTS };
    const parsed = JSON.parse(saved);
    return sanitizeLive2DPerf({
      ...LIVE2D_PERF_DEFAULTS,
      ...(parsed && typeof parsed === "object" ? parsed : {}),
    });
  } catch (_) {
    return { ...LIVE2D_PERF_DEFAULTS };
  }
}

function saveLive2DPerf(cfg) {
  try {
    localStorage.setItem(LIVE2D_PERF_STORAGE_KEY, JSON.stringify(cfg));
  } catch (_) {
    // Ignore storage quota/privacy-mode errors; settings still apply for this session
  }
}

class Live2DController {
  constructor(options) {
    this.stageEl = options.stageEl;
    this.canvasEl = options.canvasEl;
    this.bgLayerEl = options.bgLayerEl;
    this.overlayMsgEl = options.overlayMsgEl;
    this.reactionBadgeEl = options.reactionBadgeEl;
    this.expressionBarEl = options.expressionBarEl;
    this.scaleSliderEl = options.scaleSliderEl;
    this.ySliderEl = options.ySliderEl;
    this.bgBtnEl = options.bgBtnEl;
    this.bgResetBtnEl = options.bgResetBtnEl;
    this.bgFileInputEl = options.bgFileInputEl;

    // Callback injected by app.js after model config is loaded
    this.onModelInfoLoaded = options.onModelInfoLoaded || (() => {});
    // Function returning 0.0..1.0 speech loudness
    this.getSpeechAmplitude = options.getSpeechAmplitude || (() => 0.0);

    this.pixiApp = null;
    this.model = null;
    this.availableExpressions = [];
    this.activeExpression = "Neutral";
    this.touchReactions = { head: [], body: [] };
    this.expressionResetTimer = null;
    this.badgeTimer = null;

    this.baseScale = 1.0;
    this.userScale = 1.0;
    this.offsetX = 0;
    this.offsetY = 0;
    this.currentBgUrl = null;

    this.smoothedMouthOpen = 0.0;
    this.idleTime = 0.0;

    // Typed-array snapshot of resting parameter values (zero per-frame overhead)
    this.baseParamValues = null;
    this.hasDirtyMotion = false;

    // Single-owner render loop state (replaces Pixi ticker & Live2D autoUpdate)
    this._rafId = null;
    this._loopRunning = false;
    this._lastRenderTime = 0;
    this._prevFrameNow = 0;
    this._activityBoostUntil = 0;

    this.perf = loadLive2DPerf();
    this.currentModelUrl = null;
    this._resizeObserver = null;
    this._resizeTimer = null;
    this._onVisibilityChange = null;
    this._onCanvasPointerDown = null;
    this._isReloading = false;
    this._perfEls = null;
    this._perfStatusTimer = null;
    this._gazeResetTimer = null;
    this._dragHoldTimer = null;
  }

  async init() {
    if (!window.PIXI || !window.PIXI.live2d) {
      this.showOverlay(
        "Live2D runtime failed to load.<br><small>Check your internet connection and refresh.</small>"
      );
      return;
    }

    this.createPixiApp();

    this.bindStageControls();
    await this.loadActiveModelFromConfig();
  }

  createPixiApp() {
    // Explicitly toggle mipmaps both ways so unchecking Disable Mipmaps restores Pixi's POW2 default
    if (PIXI.settings && PIXI.MIPMAP_MODES) {
      PIXI.settings.MIPMAP_TEXTURES = this.perf.DISABLE_MIPMAPS
        ? PIXI.MIPMAP_MODES.OFF
        : PIXI.MIPMAP_MODES.POW2;
    }

    this.pixiApp = new PIXI.Application({
      view: this.canvasEl,
      backgroundAlpha: 0,
      antialias: this.perf.ANTIALIAS,
      resolution: this.perf.RENDER_RESOLUTION,
      autoDensity: true,
      resizeTo: this.stageEl,
      autoStart: false, // Single-owner loop only
      sharedTicker: false,
      preserveDrawingBuffer: false,
      powerPreference: this.perf.LOW_POWER_GPU ? "low-power" : "default",
    });

    const initRect = this.stageEl.getBoundingClientRect();
    let lastStageW = Math.round(initRect.width);
    let lastStageH = Math.round(initRect.height);

    this._resizeObserver = new ResizeObserver((entries) => {
      if (!this.pixiApp || document.hidden) return;
      const rect = entries[0]?.contentRect;
      const w = rect ? Math.round(rect.width) : this.stageEl.clientWidth;
      const h = rect ? Math.round(rect.height) : this.stageEl.clientHeight;
      // Ignore duplicate ticks or temporary 0x0 hidden layouts
      if (w <= 0 || h <= 0 || (w === lastStageW && h === lastStageH)) return;
      lastStageW = w;
      lastStageH = h;

      // Debounce so sliding drawers/bars reallocate WebGL once instead of 60x/s
      if (this._resizeTimer) clearTimeout(this._resizeTimer);
      this._resizeTimer = setTimeout(() => {
        this._resizeTimer = null;
        if (!this.pixiApp || document.hidden) return;
        this.pixiApp.resize();
        this.updateTransform();
        if (this.model) this.pixiApp.render();
      }, 80);
    });
    this._resizeObserver.observe(this.stageEl);

    this._onVisibilityChange = () => {
      if (!this.pixiApp) return;
      if (document.hidden) {
        this.stopRenderLoop();
      } else {
        this.pixiApp.resize();
        this.updateTransform();
        this.startRenderLoop();
      }
    };
    document.addEventListener("visibilitychange", this._onVisibilityChange);
  }

  destroyPixiApp() {
    this.stopRenderLoop();
    this.clearTimers();

    if (this._resizeTimer) {
      clearTimeout(this._resizeTimer);
      this._resizeTimer = null;
    }

    if (this._resizeObserver) {
      this._resizeObserver.disconnect();
      this._resizeObserver = null;
    }
    if (this._onVisibilityChange) {
      document.removeEventListener(
        "visibilitychange",
        this._onVisibilityChange
      );
      this._onVisibilityChange = null;
    }

    if (this.model) {
      if (this.pixiApp?.stage) {
        this.pixiApp.stage.removeChild(this.model);
      }
      this.model.destroy({ children: true, texture: true, baseTexture: true });
      this.model = null;
      this.baseParamValues = null;
      this.hasDirtyMotion = false;
    }

    if (this.pixiApp) {
      const oldGl = this.pixiApp.renderer?.gl;
      this.pixiApp.destroy(false);
      this.pixiApp = null;
      // Prompt driver to free the discarded context's shared VRAM immediately
      oldGl?.getExtension("WEBGL_lose_context")?.loseContext();
    }

    // Safe here because Pixi only renders this single Live2D model
    if (PIXI.utils && typeof PIXI.utils.clearTextureCache === "function") {
      PIXI.utils.clearTextureCache();
    }
  }

  replaceCanvas() {
    const oldCanvas = this.canvasEl;
    if (!oldCanvas) return;
    if (this._onCanvasPointerDown) {
      oldCanvas.removeEventListener("pointerdown", this._onCanvasPointerDown);
    }

    // Fresh <canvas> is required so new antialias / low-power WebGL flags take effect
    const newCanvas = document.createElement("canvas");
    if (oldCanvas.id) newCanvas.id = oldCanvas.id;
    if (oldCanvas.className) newCanvas.className = oldCanvas.className;
    if (oldCanvas.hasAttribute("aria-label")) {
      newCanvas.setAttribute(
        "aria-label",
        oldCanvas.getAttribute("aria-label")
      );
    }

    oldCanvas.replaceWith(newCanvas);
    this.canvasEl = newCanvas;
    if (this._onCanvasPointerDown) {
      newCanvas.addEventListener("pointerdown", this._onCanvasPointerDown);
    }
  }

  async reloadWithPerfSettings(nextPerf) {
    if (this._isReloading) return;
    this._isReloading = true;
    this.setPerfButtonsBusy(true);
    this.setPerfStatus("Reloading Live2D model...", 0);

    const prevUrl = this.currentModelUrl;
    const prevExpr = this.activeExpression;
    this.perf = sanitizeLive2DPerf(nextPerf);
    saveLive2DPerf(this.perf);
    this.syncPerfInputs(this.perf);

    try {
      this.destroyPixiApp();
      this.replaceCanvas();
      this.createPixiApp();

      if (prevUrl) {
        await this.loadModel(prevUrl, true);
        if (prevExpr && prevExpr !== "Neutral") {
          this.setExpression(prevExpr, 0);
        }
      }
      this.setPerfStatus("Applied & reloaded!", 2500);
      this.showReactionBadge("Live2D settings applied");
    } catch (err) {
      console.error("[Live2D Reload Error]", err);
      this.setPerfStatus("Reload failed — check F12 console", 4500);
    } finally {
      this._isReloading = false;
      this.setPerfButtonsBusy(false);
      this.updatePerfDirtyState();
    }
  }

  boostActivity(durationMs = this.perf.ACTIVITY_BOOST_MS) {
    this._activityBoostUntil = Math.max(
      this._activityBoostUntil,
      performance.now() + durationMs
    );
  }

  getTargetFps(now) {
    const isSpeaking = this.getSpeechAmplitude() > 0.02;
    const isActive = isSpeaking || now < this._activityBoostUntil;
    const fps = isActive ? this.perf.ACTIVE_FPS : this.perf.IDLE_FPS;
    return Math.max(1, Math.min(60, Number(fps) || 24));
  }

  applyMaskOptimizations(model) {
    const renderer = model?.internalModel?.renderer;
    if (!renderer) return;

    try {
      // Disable expensive per-drawable high-precision mask passes when supported
      if (typeof renderer.useHighPrecisionMask === "function") {
        renderer.useHighPrecisionMask(this.perf.HIGH_PRECISION_MASK);
      } else if (typeof renderer.useHighPrecisionMask === "boolean") {
        renderer.useHighPrecisionMask = this.perf.HIGH_PRECISION_MASK;
      }

      // Cap offscreen clipping-mask buffer size before the first draw allocates it
      const maskSize = this.perf.CLIPPING_MASK_SIZE;
      if (
        Number.isFinite(maskSize) &&
        maskSize > 0 &&
        typeof renderer.setClippingMaskBufferSize === "function"
      ) {
        renderer.setClippingMaskBufferSize(maskSize, maskSize);
      }
    } catch (err) {
      console.warn("[Live2D Mask Tuning Skipped]", err);
    }
  }

  startRenderLoop() {
    if (this._loopRunning || !this.pixiApp || !this.model || document.hidden) {
      return;
    }
    this._loopRunning = true;
    this._lastRenderTime = 0;
    this._prevFrameNow = 0;

    const tick = (now) => {
      if (
        !this._loopRunning ||
        !this.model ||
        !this.pixiApp ||
        document.hidden
      ) {
        this._loopRunning = false;
        this._rafId = null;
        return;
      }

      const targetIntervalMs = 1000 / this.getTargetFps(now);
      const elapsedMs =
        this._lastRenderTime > 0
          ? now - this._lastRenderTime
          : targetIntervalMs;

      if (elapsedMs >= targetIntervalMs - 0.5) {
        // Real ms since the previous rendered frame (clamped so stalls never explode physics)
        const dtMs =
          this._prevFrameNow > 0
            ? Math.min(Math.max(now - this._prevFrameNow, 0), 100)
            : Math.min(targetIntervalMs, 100);
        this._prevFrameNow = now;
        // Preserve small remainder so non-divisors like 24 fps average accurately on 60 Hz
        this._lastRenderTime =
          this._lastRenderTime > 0
            ? now - Math.min(elapsedMs - targetIntervalMs, targetIntervalMs)
            : now;

        const pixiDelta = dtMs / (1000 / 60);
        this.model.update(dtMs);
        this.updateIdleAnimation(pixiDelta);
        this.updateLipSync(pixiDelta);
        this.pixiApp.render();
      }

      if (this._loopRunning) {
        this._rafId = requestAnimationFrame(tick);
      }
    };

    this._rafId = requestAnimationFrame(tick);
  }

  stopRenderLoop() {
    this._loopRunning = false;
    if (this._rafId !== null) {
      cancelAnimationFrame(this._rafId);
      this._rafId = null;
    }
    this._lastRenderTime = 0;
    this._prevFrameNow = 0;
  }

  async loadActiveModelFromConfig() {
    try {
      const res = await fetch("/api/active-model");
      const info = await res.json();
      this.onModelInfoLoaded(info);

      if (!res.ok || info.error || !info.model_url) {
        this.showOverlay(
          `${info.error || "Active model not found."}<br>` +
            `<small>Check <b>character_config.py</b> and your <b>static/models/</b> folder.</small>`
        );
        return;
      }

      this.touchReactions = info.touch_reactions || { head: [], body: [] };
      this.userScale = Number(info.default_scale ?? 1.0);
      this.offsetY = Number(info.default_offset_y ?? 0);

      if (this.scaleSliderEl) this.scaleSliderEl.value = String(this.userScale);
      if (this.ySliderEl) this.ySliderEl.value = String(this.offsetY);

      await this.loadModel(info.model_url);
    } catch (err) {
      console.error("[Live2D Config Fetch Error]", err);
      this.showOverlay("Could not load model config from backend.");
    }
  }

  async loadModel(modelUrl, preservePose = false) {
    this.currentModelUrl = modelUrl;
    if (!this.pixiApp) return;

    this.showOverlay("Loading Live2D character...");
    this.clearTimers();

    if (this.model) {
      this.stopRenderLoop();
      this.pixiApp.stage.removeChild(this.model);
      this.model.destroy({ children: true, texture: true, baseTexture: true });
      this.model = null;
      this.baseParamValues = null;
      this.hasDirtyMotion = false;
    }

    try {
      const loadedModel = await PIXI.live2d.Live2DModel.from(modelUrl, {
        autoInteract: false,
        autoUpdate: false, // Single-owner loop only (stops PIXI.Ticker.shared duplicate ticks)
      });
      if ("autoUpdate" in loadedModel) loadedModel.autoUpdate = false;
      this.applyMaskOptimizations(loadedModel);

      this.model = loadedModel;
      this.pixiApp.stage.addChild(loadedModel);

      if (!preservePose) this.offsetX = 0;

      this.updateTransform();
      this.snapshotBasePose(); // Capture neutral defaults before any tap or expression runs
      this.resetGaze(true); // Always face forward on initial load / reload

      const rawExpressions =
        loadedModel.internalModel?.settings?.expressions || [];
      this.availableExpressions = rawExpressions
        .map((e) => e.Name || e.name)
        .filter(Boolean);
      this.activeExpression = "Neutral";

      this.renderExpressionButtons();
      this.hideOverlay();
      this.boostActivity(1500);
      this.startRenderLoop();
    } catch (err) {
      console.error("[Live2D Load Error]", err);
      this.showOverlay(
        "Failed to load Live2D model.<br><small>Press F12 to check for missing textures.</small>"
      );
    }
  }

  snapshotBasePose() {
    const coreModel = this.model?.internalModel?.coreModel;
    if (!coreModel || typeof coreModel.getParameterCount !== "function") {
      this.baseParamValues = null;
      return;
    }
    const count = coreModel.getParameterCount();
    const hasDefaultFn =
      typeof coreModel.getParameterDefaultValueByIndex === "function";
    const hasValueFn = typeof coreModel.getParameterValueByIndex === "function";
    if (!hasDefaultFn && !hasValueFn) {
      this.baseParamValues = null;
      return;
    }

    const defaults = new Float32Array(count);
    for (let i = 0; i < count; i++) {
      defaults[i] = hasDefaultFn
        ? coreModel.getParameterDefaultValueByIndex(i)
        : coreModel.getParameterValueByIndex(i);
    }
    this.baseParamValues = defaults;
  }

  stopMotions() {
    const motionManager = this.model?.internalModel?.motionManager;
    if (motionManager && typeof motionManager.stopAllMotions === "function") {
      motionManager.stopAllMotions();
    }
  }

  restoreBasePose() {
    const coreModel = this.model?.internalModel?.coreModel;
    if (
      !coreModel ||
      !this.baseParamValues ||
      typeof coreModel.setParameterValueByIndex !== "function"
    ) {
      this.hasDirtyMotion = false;
      return;
    }
    // Restores arm/camera/pose params that motions or expressions left behind
    for (let i = 0; i < this.baseParamValues.length; i++) {
      coreModel.setParameterValueByIndex(i, this.baseParamValues[i]);
    }
    // Overwrite Cubism 4's saved parameter buffer so old poses stop sticking
    if (typeof coreModel.saveParameters === "function") {
      coreModel.saveParameters();
    }
    this.hasDirtyMotion = false;
  }

  setExpression(expressionName, autoResetMs = 0) {
    if (!this.model) return;
    this.boostActivity();

    if (this.expressionResetTimer) {
      clearTimeout(this.expressionResetTimer);
      this.expressionResetTimer = null;
    }

    const exprManager =
      this.model.internalModel?.motionManager?.expressionManager;

    // Always stop running pose motions before resetting or changing expressions
    this.stopMotions();

    if (!expressionName || expressionName === "Neutral") {
      if (exprManager && typeof exprManager.resetExpression === "function") {
        exprManager.resetExpression();
      }
      this.restoreBasePose();
      this.activeExpression = "Neutral";
      this.highlightActiveExpressionButton();
      return;
    }

    if (this.availableExpressions.includes(expressionName)) {
      // Clear any previous expression/motion residue so poses never overlap
      if (this.activeExpression !== "Neutral" || this.hasDirtyMotion) {
        if (exprManager && typeof exprManager.resetExpression === "function") {
          exprManager.resetExpression();
        }
        this.restoreBasePose();
      }

      this.model.expression(expressionName);
      this.activeExpression = expressionName;
      this.highlightActiveExpressionButton();

      if (autoResetMs > 0) {
        this.expressionResetTimer = setTimeout(() => {
          this.setExpression("Neutral");
        }, autoResetMs);
      }
    }
  }

  scheduleExpressionReset(delayMs = 3000) {
    if (!this.model || this.activeExpression === "Neutral") return;
    this.cancelExpressionReset();

    this.expressionResetTimer = setTimeout(() => {
      this.setExpression("Neutral");
    }, delayMs);
  }

  cancelExpressionReset() {
    if (this.expressionResetTimer) {
      clearTimeout(this.expressionResetTimer);
      this.expressionResetTimer = null;
    }
  }

  playMotion(motionGroup, index = 0) {
    if (!this.model || !motionGroup) return;
    const motionGroups = this.model.internalModel?.settings?.motions || {};
    if (motionGroups[motionGroup] && motionGroups[motionGroup].length > index) {
      this.stopMotions();
      this.hasDirtyMotion = true;
      this.boostActivity();
      // Priority 3 (FORCE) lets new tap reactions interrupt an active pose motion
      this.model.motion(motionGroup, index, 3);
    }
  }

  renderExpressionButtons() {
    if (!this.expressionBarEl) return;
    this.expressionBarEl.innerHTML = "";

    const allButtons = ["Neutral", ...this.availableExpressions];
    allButtons.forEach((name) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "exp-pill-btn";
      btn.dataset.exp = name;
      btn.textContent = name;
      btn.addEventListener("click", () => {
        this.setExpression(name);
        this.showReactionBadge(`Expression: ${name}`);
      });
      this.expressionBarEl.appendChild(btn);
    });

    this.highlightActiveExpressionButton();
  }

  highlightActiveExpressionButton() {
    if (!this.expressionBarEl) return;
    this.expressionBarEl.querySelectorAll(".exp-pill-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.exp === this.activeExpression);
    });
  }

  updateIdleAnimation(delta) {
    const coreModel = this.model.internalModel?.coreModel;
    if (!coreModel || typeof coreModel.setParameterValueById !== "function")
      return;

    // Cap delta to ~100 ms (6 frames at 60 fps) so 15 fps idle keeps natural speed
    const safeDelta = Math.min(Number.isFinite(delta) ? delta : 1, 6.0);
    this.idleTime += safeDelta * 0.035;

    // Gentle chest breathing cycle
    const breathValue = (Math.sin(this.idleTime * 1.4) + 1) * 0.5;
    coreModel.setParameterValueById("ParamBreath", breathValue);

    // Subtle additive head & body sway
    if (typeof coreModel.addParameterValueById === "function") {
      coreModel.addParameterValueById(
        "ParamAngleX",
        Math.sin(this.idleTime * 0.7) * 0.3 // default 2.2, set 0 to remove left-right sway
      );
      coreModel.addParameterValueById(
        "ParamAngleZ",
        Math.cos(this.idleTime * 0.55) * 0.8 // default 1.8, set 0 to remove tilt sway
      );
      coreModel.addParameterValueById(
        "ParamBodyAngleX",
        Math.sin(this.idleTime * 0.45) * 0.8 // default 1.2, set 0 to remove body sway
      );
    }
  }

  updateLipSync(delta = 1) {
    const coreModel = this.model.internalModel?.coreModel;
    if (!coreModel || typeof coreModel.setParameterValueById !== "function")
      return;

    // Frame-rate independent smoothing (feels identical at 15, 24, 30, or 60 fps)
    const safeDelta = Math.min(Number.isFinite(delta) ? delta : 1, 6.0);
    const smoothFactor = 1 - Math.pow(1 - 0.42, safeDelta);
    const targetOpen = this.getSpeechAmplitude();
    this.smoothedMouthOpen +=
      (targetOpen - this.smoothedMouthOpen) * smoothFactor;
    if (targetOpen === 0 && this.smoothedMouthOpen < 0.002) {
      this.smoothedMouthOpen = 0;
    }
    coreModel.setParameterValueById("ParamMouthOpenY", this.smoothedMouthOpen);
  }

  handleModelTap(clientX, clientY) {
    if (!this.model) return;

    const rect = this.canvasEl.getBoundingClientRect();
    const clickX = clientX - rect.left;
    const clickY = clientY - rect.top;

    const bounds = this.model.getBounds();
    const isInside =
      clickX >= bounds.x &&
      clickX <= bounds.x + bounds.width &&
      clickY >= bounds.y &&
      clickY <= bounds.y + bounds.height;

    if (!isInside) return;

    const relativeY = (clickY - bounds.y) / Math.max(bounds.height, 1);
    const zone = relativeY < 0.38 ? "head" : "body";
    const pool = this.touchReactions[zone] || [];

    if (pool.length === 0) return;

    const pick = pool[Math.floor(Math.random() * pool.length)];
    if (pick.expression) this.setExpression(pick.expression, 3500);
    if (pick.motion_group)
      this.playMotion(pick.motion_group, pick.motion_index || 0);
    if (pick.label) this.showReactionBadge(pick.label);
  }

  // (Optional tweak if you want zero idle left-to-right head sway too: inside updateIdleAnimation(delta), set 2.2, 1.8, and 1.2 to 0 while keeping ParamBreath untouched.)
  bindStageControls() {
    let isPointerDown = false;
    let activePointerId = null;
    let isTouchGesture = false;
    let dragUnlocked = false;
    let headpatMode = false;
    let hasDragged = false;
    let downX = 0;
    let downY = 0;
    let lastX = 0;
    let lastY = 0;
    let startOffsetX = 0;
    let startOffsetY = 0;

    const clearHoldTimer = () => {
      if (this._dragHoldTimer) {
        clearTimeout(this._dragHoldTimer);
        this._dragHoldTimer = null;
      }
    };

    // Prevents Android Firefox long-press context menu from interrupting 0.6s hold-to-drag
    this.stageEl.addEventListener("contextmenu", (e) => {
      if (e.target === this.canvasEl) e.preventDefault();
    });

    this._onCanvasPointerDown = (e) => {
      if (!this.model) return;
      // Ignore extra fingers while one touch gesture is already active
      if (isPointerDown && e.pointerId !== activePointerId) return;

      isPointerDown = true;
      activePointerId = e.pointerId;
      isTouchGesture = e.pointerType === "touch";
      hasDragged = false;
      headpatMode = false;
      downX = lastX = e.clientX;
      downY = lastY = e.clientY;
      startOffsetX = this.offsetX;
      startOffsetY = this.offsetY;

      this.lookAtClientPoint(e.clientX, e.clientY);

      clearHoldTimer();
      const holdMs = isTouchGesture
        ? LIVE2D_GAZE.TOUCH_HOLD_TO_DRAG_MS
        : LIVE2D_GAZE.DESKTOP_HOLD_TO_DRAG_MS;

      if (holdMs > 0) {
        dragUnlocked = false;
        this._dragHoldTimer = setTimeout(() => {
          this._dragHoldTimer = null;
          if (!isPointerDown || headpatMode || dragUnlocked) return;
          dragUnlocked = true;
          // Anchor drag origin to current finger pos so unlocking never jumps
          downX = lastX;
          downY = lastY;
          startOffsetX = this.offsetX;
          startOffsetY = this.offsetY;
          this.boostActivity(1200);
          this.showReactionBadge("Hold active — drag to move");
        }, holdMs);
      } else {
        dragUnlocked = true;
      }
    };
    this.canvasEl.addEventListener("pointerdown", this._onCanvasPointerDown);

    // Desktop clicks anywhere in the window also turn her gaze toward the click
    window.addEventListener("pointerdown", (e) => {
      if (!this.model || e.pointerType === "touch") return;
      if (e.target === this.canvasEl) return; // Already handled above
      this.lookAtClientPoint(e.clientX, e.clientY);
      this.scheduleGazeReset(LIVE2D_GAZE.MOUSE_RESET_MS);
    });

    window.addEventListener("pointermove", (e) => {
      if (!this.model) return;
      const isMouseOrPen = e.pointerType !== "touch";

      // Desktop: track cursor across the entire browser window; reset 0.5s after stopping
      if (isMouseOrPen) {
        this.lookAtClientPoint(e.clientX, e.clientY);
        this.scheduleGazeReset(LIVE2D_GAZE.MOUSE_RESET_MS);
      }

      if (!isPointerDown || e.pointerId !== activePointerId) return;

      lastX = e.clientX;
      lastY = e.clientY;
      const dx = e.clientX - downX;
      const dy = e.clientY - downY;
      const moveThreshold = isTouchGesture
        ? LIVE2D_GAZE.TOUCH_MOVE_THRESHOLD
        : LIVE2D_GAZE.DESKTOP_MOVE_THRESHOLD;

      // Touch: follow finger for both headpat slides and dragging
      if (!isMouseOrPen) {
        this.lookAtClientPoint(e.clientX, e.clientY);
      }

      if (!dragUnlocked) {
        // Moving before the 0.6s hold completes locks this gesture into headpat/gaze mode
        if (Math.hypot(dx, dy) > moveThreshold) {
          clearHoldTimer();
          headpatMode = true;
        }
        return;
      }

      if (
        !hasDragged &&
        Math.hypot(dx, dy) > (isTouchGesture ? 4 : moveThreshold)
      ) {
        hasDragged = true;
      }

      if (hasDragged) {
        this.boostActivity(1000);
        this.offsetX = startOffsetX + dx;
        this.offsetY = startOffsetY + dy;
        if (this.ySliderEl) {
          this.ySliderEl.value = String(
            Math.max(-300, Math.min(300, Math.round(this.offsetY)))
          );
        }
        this.updateTransform();
      }
    });

    const endPointer = (e) => {
      if (!isPointerDown || e.pointerId !== activePointerId) return;
      clearHoldTimer();

      const wasTap =
        !hasDragged && !dragUnlocked && !headpatMode && e.type === "pointerup";
      // Desktop instant-drag starts with dragUnlocked=true, so check !hasDragged directly
      const wasDesktopClick =
        !isTouchGesture &&
        LIVE2D_GAZE.DESKTOP_HOLD_TO_DRAG_MS <= 0 &&
        !hasDragged &&
        e.type === "pointerup";
      const resetDelay = isTouchGesture
        ? LIVE2D_GAZE.TOUCH_RESET_MS
        : LIVE2D_GAZE.MOUSE_RESET_MS;

      isPointerDown = false;
      activePointerId = null;
      isTouchGesture = false;
      dragUnlocked = false;
      headpatMode = false;
      hasDragged = false;

      this.scheduleGazeReset(resetDelay);
      if (wasTap || wasDesktopClick) {
        this.handleModelTap(e.clientX, e.clientY);
      }
    };

    window.addEventListener("pointerup", endPointer);
    window.addEventListener("pointercancel", endPointer);

    if (this.scaleSliderEl) {
      this.scaleSliderEl.addEventListener("input", () => {
        this.userScale = parseFloat(this.scaleSliderEl.value) || 1.0;
        this.boostActivity(1000);
        this.updateTransform();
      });
    }

    if (this.ySliderEl) {
      this.ySliderEl.addEventListener("input", () => {
        this.offsetY = parseFloat(this.ySliderEl.value) || 0;
        this.boostActivity(1000);
        this.updateTransform();
      });
    }

    if (this.bgBtnEl && this.bgFileInputEl) {
      this.bgBtnEl.addEventListener("click", () => this.bgFileInputEl.click());
      this.bgFileInputEl.addEventListener("change", () => {
        const file = this.bgFileInputEl.files?.[0];
        if (!file) return;

        if (this.currentBgUrl) URL.revokeObjectURL(this.currentBgUrl);
        this.currentBgUrl = URL.createObjectURL(file);
        this.bgLayerEl.style.backgroundImage = `url("${this.currentBgUrl}")`;
        if (this.bgResetBtnEl) this.bgResetBtnEl.classList.remove("hidden");
      });
    }

    if (this.bgResetBtnEl) {
      this.bgResetBtnEl.addEventListener("click", () => {
        if (this.currentBgUrl) {
          URL.revokeObjectURL(this.currentBgUrl);
          this.currentBgUrl = null;
        }
        this.bgLayerEl.style.backgroundImage = "";
        if (this.bgFileInputEl) this.bgFileInputEl.value = "";
        this.bgResetBtnEl.classList.add("hidden");
      });
    }

    this.bindPerfControls();
  }

  updateTransform() {
    if (!this.model || !this.pixiApp) return;

    const stageWidth =
      this.pixiApp.renderer.width / this.pixiApp.renderer.resolution;
    const stageHeight =
      this.pixiApp.renderer.height / this.pixiApp.renderer.resolution;

    const unscaledHeight = this.model.height / (this.model.scale.y || 1);
    this.baseScale = (stageHeight * 0.88) / Math.max(unscaledHeight, 1);

    this.model.scale.set(this.baseScale * this.userScale);
    this.model.anchor.set(0.5, 0.5);
    this.model.x = stageWidth * 0.5 + this.offsetX;
    this.model.y = stageHeight * 0.54 + this.offsetY;
  }

  showOverlay(htmlMsg) {
    if (!this.overlayMsgEl) return;
    this.overlayMsgEl.innerHTML = htmlMsg;
    this.overlayMsgEl.classList.remove("hidden");
  }

  hideOverlay() {
    if (!this.overlayMsgEl) return;
    this.overlayMsgEl.classList.add("hidden");
  }

  showReactionBadge(text) {
    if (!this.reactionBadgeEl) return;
    this.reactionBadgeEl.textContent = text;
    this.reactionBadgeEl.classList.remove("hidden");

    if (this.badgeTimer) clearTimeout(this.badgeTimer);
    this.badgeTimer = setTimeout(() => {
      this.reactionBadgeEl.classList.add("hidden");
    }, 2400);
  }

  bindPerfControls() {
    const panel = document.getElementById("l2d-perf-panel");
    if (!panel) return;

    const els = {
      activeFps: document.getElementById("l2d-perf-active-fps"),
      activeFpsVal: document.getElementById("l2d-perf-active-fps-val"),
      idleFps: document.getElementById("l2d-perf-idle-fps"),
      idleFpsVal: document.getElementById("l2d-perf-idle-fps-val"),
      res: document.getElementById("l2d-perf-res"),
      resVal: document.getElementById("l2d-perf-res-val"),
      mask: document.getElementById("l2d-perf-mask"),
      maskVal: document.getElementById("l2d-perf-mask-val"),
      antialias: document.getElementById("l2d-perf-antialias"),
      noMipmaps: document.getElementById("l2d-perf-no-mipmaps"),
      hpMask: document.getElementById("l2d-perf-hp-mask"),
      lowPower: document.getElementById("l2d-perf-low-power"),
      status: document.getElementById("l2d-perf-status"),
      defaultsBtn: document.getElementById("l2d-perf-defaults-btn"),
      cancelBtn: document.getElementById("l2d-perf-cancel-btn"),
      applyBtn: document.getElementById("l2d-perf-apply-btn"),
    };
    this._perfEls = els;
    this.syncPerfInputs(this.perf);

    // Keep Idle FPS <= Active FPS live while dragging
    const onDraftChange = (changedKey) => {
      if (
        changedKey === "idle" &&
        Number(els.idleFps.value) > Number(els.activeFps.value)
      ) {
        els.activeFps.value = els.idleFps.value;
      } else if (
        changedKey === "active" &&
        Number(els.activeFps.value) < Number(els.idleFps.value)
      ) {
        els.idleFps.value = els.activeFps.value;
      }
      this.refreshPerfReadouts();
      this.updatePerfDirtyState();
    };

    els.activeFps?.addEventListener("input", () => onDraftChange("active"));
    els.idleFps?.addEventListener("input", () => onDraftChange("idle"));
    els.res?.addEventListener("input", () => onDraftChange("res"));
    els.mask?.addEventListener("input", () => onDraftChange("mask"));
    for (const cb of [els.antialias, els.noMipmaps, els.hpMask, els.lowPower]) {
      cb?.addEventListener("change", () => onDraftChange("check"));
    }

    els.defaultsBtn?.addEventListener("click", () => {
      if (this._isReloading) return;
      this.syncPerfInputs(LIVE2D_PERF_DEFAULTS);
      this.updatePerfDirtyState();
    });

    els.cancelBtn?.addEventListener("click", () => {
      if (this._isReloading) return;
      this.syncPerfInputs(this.perf);
      this.setPerfStatus("Changes discarded", 1800);
      if (els.cancelBtn) els.cancelBtn.disabled = true;
    });

    els.applyBtn?.addEventListener("click", () => {
      if (this._isReloading) return;
      this.reloadWithPerfSettings(this.readPerfInputs());
    });
  }

  readPerfInputs() {
    const els = this._perfEls;
    if (!els) return { ...this.perf };
    const maskIdx = Math.max(
      0,
      Math.min(MASK_SIZE_STEPS.length - 1, Number(els.mask?.value) || 0)
    );
    return sanitizeLive2DPerf({
      ...this.perf,
      ACTIVE_FPS: Number(els.activeFps?.value),
      IDLE_FPS: Number(els.idleFps?.value),
      RENDER_RESOLUTION: Number(els.res?.value),
      CLIPPING_MASK_SIZE: MASK_SIZE_STEPS[maskIdx],
      ANTIALIAS: Boolean(els.antialias?.checked),
      DISABLE_MIPMAPS: Boolean(els.noMipmaps?.checked),
      HIGH_PRECISION_MASK: Boolean(els.hpMask?.checked),
      LOW_POWER_GPU: Boolean(els.lowPower?.checked),
    });
  }

  syncPerfInputs(cfg) {
    const els = this._perfEls;
    if (!els || !cfg) return;
    if (els.activeFps) els.activeFps.value = String(cfg.ACTIVE_FPS);
    if (els.idleFps) els.idleFps.value = String(cfg.IDLE_FPS);
    if (els.res) els.res.value = String(cfg.RENDER_RESOLUTION);
    const maskIdx = MASK_SIZE_STEPS.indexOf(cfg.CLIPPING_MASK_SIZE);
    if (els.mask) els.mask.value = String(maskIdx >= 0 ? maskIdx : 1);
    if (els.antialias) els.antialias.checked = Boolean(cfg.ANTIALIAS);
    if (els.noMipmaps) els.noMipmaps.checked = Boolean(cfg.DISABLE_MIPMAPS);
    if (els.hpMask) els.hpMask.checked = Boolean(cfg.HIGH_PRECISION_MASK);
    if (els.lowPower) els.lowPower.checked = Boolean(cfg.LOW_POWER_GPU);
    this.refreshPerfReadouts();
  }

  refreshPerfReadouts() {
    const els = this._perfEls;
    if (!els) return;
    if (els.activeFpsVal && els.activeFps)
      els.activeFpsVal.textContent = `${els.activeFps.value} fps`;
    if (els.idleFpsVal && els.idleFps)
      els.idleFpsVal.textContent = `${els.idleFps.value} fps`;
    if (els.resVal && els.res)
      els.resVal.textContent = `${Number(els.res.value).toFixed(2)}×`;
    if (els.maskVal && els.mask) {
      const idx = Math.max(
        0,
        Math.min(MASK_SIZE_STEPS.length - 1, Number(els.mask.value) || 0)
      );
      els.maskVal.textContent = `${MASK_SIZE_STEPS[idx]} px`;
    }
  }

  hasUnsavedPerfChanges() {
    const draft = this.readPerfInputs();
    const cur = this.perf;
    return (
      draft.ACTIVE_FPS !== cur.ACTIVE_FPS ||
      draft.IDLE_FPS !== cur.IDLE_FPS ||
      draft.RENDER_RESOLUTION !== cur.RENDER_RESOLUTION ||
      draft.CLIPPING_MASK_SIZE !== cur.CLIPPING_MASK_SIZE ||
      draft.ANTIALIAS !== cur.ANTIALIAS ||
      draft.DISABLE_MIPMAPS !== cur.DISABLE_MIPMAPS ||
      draft.HIGH_PRECISION_MASK !== cur.HIGH_PRECISION_MASK ||
      draft.LOW_POWER_GPU !== cur.LOW_POWER_GPU
    );
  }

  updatePerfDirtyState() {
    const els = this._perfEls;
    if (!els || this._isReloading) return;
    const dirty = this.hasUnsavedPerfChanges();
    if (els.cancelBtn) els.cancelBtn.disabled = !dirty;
    if (dirty) {
      this.setPerfStatus("Unsaved changes — tap Apply to reload", 0);
    } else {
      this.setPerfStatus("Saved locally · Apply reloads model", 0);
    }
  }

  setPerfButtonsBusy(busy) {
    const els = this._perfEls;
    if (!els) return;
    if (els.defaultsBtn) els.defaultsBtn.disabled = busy;
    if (els.cancelBtn)
      els.cancelBtn.disabled = busy || !this.hasUnsavedPerfChanges();
    if (els.applyBtn) {
      els.applyBtn.disabled = busy;
      els.applyBtn.textContent = busy ? "Applying..." : "Apply";
    }
  }

  setPerfStatus(msg, clearMs = 0) {
    const els = this._perfEls;
    if (!els?.status) return;
    els.status.textContent = msg || "";
    if (this._perfStatusTimer) {
      clearTimeout(this._perfStatusTimer);
      this._perfStatusTimer = null;
    }
    if (msg && clearMs > 0) {
      this._perfStatusTimer = setTimeout(() => {
        if (els.status)
          els.status.textContent = "Saved locally · Apply reloads model";
      }, clearMs);
    }
  }

  lookAtClientPoint(clientX, clientY) {
    const fc = this.model?.internalModel?.focusController;
    if (!fc || typeof fc.focus !== "function" || !this.canvasEl) return;

    const rect = this.canvasEl.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;

    const bounds = this.model.getBounds();
    const faceClientX = rect.left + bounds.x + bounds.width * 0.5;
    const faceClientY =
      rect.top +
      bounds.y +
      Math.max(bounds.height, 1) * LIVE2D_GAZE.FACE_Y_RATIO;

    // Normalize across the window so full default turn feels smooth (no nose-center snap)
    const radiusX = Math.max(window.innerWidth * 0.45, 220);
    const radiusY = Math.max(window.innerHeight * 0.45, 220);
    const tx = Math.max(-1, Math.min(1, (clientX - faceClientX) / radiusX));
    const ty = Math.max(-1, Math.min(1, -(clientY - faceClientY) / radiusY));

    this.cancelGazeReset();
    fc.focus(tx, ty, false);
    if (LIVE2D_GAZE.BOOST_FPS_ON_GAZE) this.boostActivity(900);
  }

  cancelGazeReset() {
    if (this._gazeResetTimer) {
      clearTimeout(this._gazeResetTimer);
      this._gazeResetTimer = null;
    }
  }

  scheduleGazeReset(delayMs) {
    this.cancelGazeReset();
    this._gazeResetTimer = setTimeout(() => {
      this._gazeResetTimer = null;
      this.resetGaze(false);
    }, Math.max(0, Number(delayMs) || 0));
  }

  resetGaze(instant = false) {
    this.cancelGazeReset();
    const fc = this.model?.internalModel?.focusController;
    if (fc && typeof fc.focus === "function") {
      fc.focus(0, 0, Boolean(instant));
      if (!instant && LIVE2D_GAZE.BOOST_FPS_ON_GAZE) this.boostActivity(800);
    }
  }

  clearTimers() {
    if (this.expressionResetTimer) {
      clearTimeout(this.expressionResetTimer);
      this.expressionResetTimer = null;
    }
    if (this.badgeTimer) {
      clearTimeout(this.badgeTimer);
      this.badgeTimer = null;
    }
    this.cancelGazeReset();
    if (this._dragHoldTimer) {
      clearTimeout(this._dragHoldTimer);
      this._dragHoldTimer = null;
    }
  }
}
