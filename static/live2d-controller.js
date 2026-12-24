/**
 * Modular, Config-Driven Live2D Controller.
 * Reads active model path, default framing, expressions, and touch reactions
 * from /api/active-model (backed by character_config.py).
 */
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
  }

  async init() {
    if (!window.PIXI || !window.PIXI.live2d) {
      this.showOverlay(
        "Live2D runtime failed to load.<br><small>Check your internet connection and refresh.</small>"
      );
      return;
    }

    // Tuned for Intel UHD Graphics & mobile GPUs
    this.pixiApp = new PIXI.Application({
      view: this.canvasEl,
      backgroundAlpha: 0,
      antialias: true,
      resolution: Math.min(window.devicePixelRatio || 1, 1.5),
      autoDensity: true,
      resizeTo: this.stageEl,
    });

    this.pixiApp.ticker.add((delta) => {
      if (!this.model) return;
      this.updateIdleAnimation(delta);
      this.updateLipSync();
    });

    const resizeObserver = new ResizeObserver(() => {
      // Skip wasted off-screen WebGL resizes while tab/app is backgrounded
      if (this.pixiApp && !document.hidden) {
        this.pixiApp.resize();
        this.updateTransform();
      }
    });
    resizeObserver.observe(this.stageEl);

    // Pause WebGL render loop when hidden to save Android battery & laptop GPU
    this._onVisibilityChange = () => {
      if (!this.pixiApp) return;
      if (document.hidden) {
        if (this.pixiApp.ticker.started) this.pixiApp.ticker.stop();
      } else {
        this.pixiApp.resize();
        this.updateTransform();
        if (!this.pixiApp.ticker.started) this.pixiApp.ticker.start();
      }
    };
    document.addEventListener("visibilitychange", this._onVisibilityChange);
    if (document.hidden && this.pixiApp.ticker.started) {
      this.pixiApp.ticker.stop();
    }

    this.bindStageControls();
    await this.loadActiveModelFromConfig();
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

  async loadModel(modelUrl) {
    if (!this.pixiApp) return;

    this.showOverlay("Loading Live2D character...");
    this.clearTimers();

    if (this.model) {
      this.pixiApp.stage.removeChild(this.model);
      this.model.destroy({ children: true, texture: true, baseTexture: true });
      this.model = null;
      this.baseParamValues = null;
      this.hasDirtyMotion = false;
    }

    try {
      const loadedModel = await PIXI.live2d.Live2DModel.from(modelUrl, {
        autoInteract: true,
      });

      this.model = loadedModel;
      this.pixiApp.stage.addChild(loadedModel);

      this.offsetX = 0;
      this.updateTransform();
      this.snapshotBasePose(); // Capture neutral defaults before any tap or expression runs

      const rawExpressions =
        loadedModel.internalModel?.settings?.expressions || [];
      this.availableExpressions = rawExpressions
        .map((e) => e.Name || e.name)
        .filter(Boolean);
      this.activeExpression = "Neutral";

      this.renderExpressionButtons();
      this.hideOverlay();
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

    // Cap frame delta (~50 ms at 60 fps) to prevent sway jumps after tab suspension
    const safeDelta = Math.min(Number.isFinite(delta) ? delta : 1, 3.0);
    this.idleTime += safeDelta * 0.035;

    // Gentle chest breathing cycle
    const breathValue = (Math.sin(this.idleTime * 1.4) + 1) * 0.5;
    coreModel.setParameterValueById("ParamBreath", breathValue);

    // Subtle additive head & body sway
    if (typeof coreModel.addParameterValueById === "function") {
      coreModel.addParameterValueById(
        "ParamAngleX",
        Math.sin(this.idleTime * 0.7) * 2.2
      );
      coreModel.addParameterValueById(
        "ParamAngleZ",
        Math.cos(this.idleTime * 0.55) * 1.8
      );
      coreModel.addParameterValueById(
        "ParamBodyAngleX",
        Math.sin(this.idleTime * 0.45) * 1.2
      );
    }
  }

  updateLipSync() {
    const coreModel = this.model.internalModel?.coreModel;
    if (!coreModel || typeof coreModel.setParameterValueById !== "function")
      return;

    const targetOpen = this.getSpeechAmplitude();
    this.smoothedMouthOpen += (targetOpen - this.smoothedMouthOpen) * 0.42;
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

  bindStageControls() {
    let isPointerDown = false;
    let hasDragged = false;
    let downX = 0;
    let downY = 0;
    let startOffsetX = 0;
    let startOffsetY = 0;

    this.canvasEl.addEventListener("pointerdown", (e) => {
      if (!this.model) return;
      isPointerDown = true;
      hasDragged = false;
      downX = e.clientX;
      downY = e.clientY;
      startOffsetX = this.offsetX;
      startOffsetY = this.offsetY;
    });

    window.addEventListener("pointermove", (e) => {
      if (!isPointerDown) return;
      const dx = e.clientX - downX;
      const dy = e.clientY - downY;
      const threshold = e.pointerType === "touch" ? 10 : 6;

      if (!hasDragged && Math.hypot(dx, dy) > threshold) {
        hasDragged = true;
      }

      if (hasDragged) {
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
      if (!isPointerDown) return;
      isPointerDown = false;
      if (!hasDragged && e.type === "pointerup") {
        this.handleModelTap(e.clientX, e.clientY);
      }
    };

    window.addEventListener("pointerup", endPointer);
    window.addEventListener("pointercancel", endPointer);

    if (this.scaleSliderEl) {
      this.scaleSliderEl.addEventListener("input", () => {
        this.userScale = parseFloat(this.scaleSliderEl.value) || 1.0;
        this.updateTransform();
      });
    }

    if (this.ySliderEl) {
      this.ySliderEl.addEventListener("input", () => {
        this.offsetY = parseFloat(this.ySliderEl.value) || 0;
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

  clearTimers() {
    if (this.expressionResetTimer) clearTimeout(this.expressionResetTimer);
    if (this.badgeTimer) clearTimeout(this.badgeTimer);
  }
}
