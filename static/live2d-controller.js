/**
 * Modular Live2D Stage, Expression, Idle Animation & Touch Controller
 * Designed for Cubism 4 models (e.g., March 7th) with zero external dependencies
 * beyond PixiJS v6 and pixi-live2d-display.
 */
class Live2DController {
  constructor(options) {
    this.stageEl = options.stageEl;
    this.canvasEl = options.canvasEl;
    this.bgLayerEl = options.bgLayerEl;
    this.overlayMsgEl = options.overlayMsgEl;
    this.reactionBadgeEl = options.reactionBadgeEl;
    this.expressionBarEl = options.expressionBarEl;
    this.modelSelectEl = options.modelSelectEl;
    this.scaleSliderEl = options.scaleSliderEl;
    this.ySliderEl = options.ySliderEl;
    this.bgBtnEl = options.bgBtnEl;
    this.bgResetBtnEl = options.bgResetBtnEl;
    this.bgFileInputEl = options.bgFileInputEl;

    // Function returning 0.0..1.0 speech loudness (injected by app.js)
    this.getSpeechAmplitude = options.getSpeechAmplitude || (() => 0.0);

    // Internal Runtime State
    this.pixiApp = null;
    this.model = null;
    this.availableExpressions = [];
    this.activeExpression = "Neutral";
    this.expressionResetTimer = null;
    this.badgeTimer = null;

    // Positioning & Scale State
    this.baseScale = 1.0;
    this.userScale = 1.0;
    this.offsetX = 0;
    this.offsetY = 0;
    this.currentBgUrl = null;

    // Animation State
    this.smoothedMouthOpen = 0.0;
    this.idleTime = 0.0;
  }

  // -----------------------------------------------------------------------
  // 1. INITIALIZATION & 60 FPS RENDER LOOP
  // -----------------------------------------------------------------------
  async init() {
    if (!window.PIXI || !window.PIXI.live2d) {
      this.showOverlay(
        "Live2D runtime failed to load.<br><small>Check internet connection and refresh.</small>"
      );
      return;
    }

    // Tuned for Intel UHD Graphics (caps pixel density at 1.5x to keep 60 FPS)
    this.pixiApp = new PIXI.Application({
      view: this.canvasEl,
      backgroundAlpha: 0,
      antialias: true,
      resolution: Math.min(window.devicePixelRatio || 1, 1.5),
      autoDensity: true,
      resizeTo: this.stageEl,
    });

    // Main 60 FPS Animation Loop: Lip-Sync + Procedural Idle Breathing/Sway
    this.pixiApp.ticker.add((delta) => {
      if (!this.model) return;
      this.updateIdleAnimation(delta);
      this.updateLipSync();
    });

    // Keep model centered if browser window resizes
    const resizeObserver = new ResizeObserver(() => {
      if (this.pixiApp) {
        this.pixiApp.resize();
        this.updateTransform();
      }
    });
    resizeObserver.observe(this.stageEl);

    this.bindStageControls();
    await this.discoverAndLoadModels();
  }

  // -----------------------------------------------------------------------
  // 2. MODEL DISCOVERY & LOADING
  // -----------------------------------------------------------------------
  async discoverAndLoadModels() {
    try {
      const res = await fetch("/api/models");
      const data = await res.json();
      const models = data.models || [];

      if (models.length === 0) {
        this.showOverlay(
          "No Live2D model found.<br><small>Paste your model folder into <b>static/models/</b> and refresh.</small>"
        );
        return;
      }

      if (models.length > 1 && this.modelSelectEl) {
        this.modelSelectEl.innerHTML = "";
        models.forEach((m) => {
          const opt = document.createElement("option");
          opt.value = m.url;
          opt.textContent = m.name;
          this.modelSelectEl.appendChild(opt);
        });
        this.modelSelectEl.classList.remove("hidden");
        this.modelSelectEl.addEventListener("change", () => {
          this.loadModel(this.modelSelectEl.value);
        });
      }

      await this.loadModel(models[0].url);
    } catch (err) {
      console.error("[Live2D Discovery Error]", err);
      this.showOverlay("Could not scan static/models/ folder.");
    }
  }

  async loadModel(modelUrl) {
    if (!this.pixiApp) return;

    this.showOverlay("Loading Live2D character...");
    this.clearTimers();

    // Clean up previous model GPU textures before loading a new one
    if (this.model) {
      this.pixiApp.stage.removeChild(this.model);
      this.model.destroy({ children: true, texture: true, baseTexture: true });
      this.model = null;
    }

    try {
      const loadedModel = await PIXI.live2d.Live2DModel.from(modelUrl, {
        autoInteract: true, // Eyes and head follow mouse pointer smoothly
      });

      this.model = loadedModel;
      this.pixiApp.stage.addChild(loadedModel);

      // Reset stage position
      this.offsetX = 0;
      this.offsetY = 0;
      if (this.ySliderEl) this.ySliderEl.value = "0";
      this.updateTransform();

      // Read expression list directly from the loaded model's settings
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

  // -----------------------------------------------------------------------
  // 3. EXPRESSION & SPECIAL MOTION CONTROLLER
  // -----------------------------------------------------------------------
  setExpression(expressionName, autoResetMs = 0) {
    if (!this.model) return;

    if (this.expressionResetTimer) {
      clearTimeout(this.expressionResetTimer);
      this.expressionResetTimer = null;
    }

    const exprManager =
      this.model.internalModel?.motionManager?.expressionManager;

    // Reset back to default neutral face
    if (!expressionName || expressionName === "Neutral") {
      if (exprManager && typeof exprManager.resetExpression === "function") {
        exprManager.resetExpression();
      }
      this.activeExpression = "Neutral";
      this.highlightActiveExpressionButton();
      return;
    }

    // Check if the loaded model actually has this expression
    if (this.availableExpressions.includes(expressionName)) {
      this.model.expression(expressionName);
      this.activeExpression = expressionName;
      this.highlightActiveExpressionButton();

      // Optionally return to Neutral after X milliseconds (used for touch taps)
      if (autoResetMs > 0) {
        this.expressionResetTimer = setTimeout(() => {
          this.setExpression("Neutral");
        }, autoResetMs);
      }
    }
  }

  playSpecialMotion(index = 0) {
    if (!this.model) return;
    const motionGroups = this.model.internalModel?.settings?.motions || {};
    if (
      motionGroups.SpecialActions &&
      motionGroups.SpecialActions.length > index
    ) {
      // Priority 2 ensures user tap motions play smoothly over idle sway
      this.model.motion("SpecialActions", index, 2);
    }
  }

  renderExpressionButtons() {
    if (!this.expressionBarEl) return;
    this.expressionBarEl.innerHTML = "";

    if (this.availableExpressions.length === 0) {
      this.expressionBarEl.classList.add("hidden");
      return;
    }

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

    this.expressionBarEl.classList.remove("hidden");
    this.highlightActiveExpressionButton();
  }

  highlightActiveExpressionButton() {
    if (!this.expressionBarEl) return;
    const buttons = this.expressionBarEl.querySelectorAll(".exp-pill-btn");
    buttons.forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.exp === this.activeExpression);
    });
  }

  // -----------------------------------------------------------------------
  // 4. PROCEDURAL IDLE ANIMATION & 60 FPS LIP-SYNC
  // -----------------------------------------------------------------------
  updateIdleAnimation(delta) {
    const coreModel = this.model.internalModel?.coreModel;
    if (!coreModel || typeof coreModel.setParameterValueById !== "function")
      return;

    // Advance smooth time counter (~60 units per second)
    this.idleTime += delta * 0.035;

    // 1. Gentle chest breathing cycle (0.0 -> 1.0 -> 0.0)
    const breathValue = (Math.sin(this.idleTime * 1.4) + 1) * 0.5;
    coreModel.setParameterValueById("ParamBreath", breathValue);

    // 2. Subtle organic head & body sway (layered additively so mouse tracking still works)
    if (typeof coreModel.addParameterValueById === "function") {
      const gentleSwayX = Math.sin(this.idleTime * 0.7) * 2.2;
      const gentleTiltZ = Math.cos(this.idleTime * 0.55) * 1.8;
      const bodySwayX = Math.sin(this.idleTime * 0.45) * 1.2;

      coreModel.addParameterValueById("ParamAngleX", gentleSwayX);
      coreModel.addParameterValueById("ParamAngleZ", gentleTiltZ);
      coreModel.addParameterValueById("ParamBodyAngleX", bodySwayX);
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

  // -----------------------------------------------------------------------
  // 5. SMART BOUNDING-BOX TOUCH REACTIONS & STAGE CONTROLS
  // -----------------------------------------------------------------------
  handleModelTap(clientX, clientY) {
    if (!this.model) return;

    const rect = this.canvasEl.getBoundingClientRect();
    const clickX = clientX - rect.left;
    const clickY = clientY - rect.top;

    // Check if click landed inside the character's visible bounds
    const bounds = this.model.getBounds();
    const isInsideCharacter =
      clickX >= bounds.x &&
      clickX <= bounds.x + bounds.width &&
      clickY >= bounds.y &&
      clickY <= bounds.y + bounds.height;

    if (!isInsideCharacter) return;

    // Calculate vertical tap position (0.0 = top of head, 1.0 = bottom of feet)
    const relativeY = (clickY - bounds.y) / Math.max(bounds.height, 1);

    if (relativeY < 0.38) {
      // HEADPAT ZONE (Top 38%): Cute blush or star eyes + wink animation (motion 0)
      const headReactions = [
        { exp: "Blush", label: "Headpat! (Blush)", motionIdx: 0 },
        { exp: "Star eyes", label: "Headpat! (Star eyes)", motionIdx: 0 },
      ];
      const pick =
        headReactions[Math.floor(Math.random() * headReactions.length)];
      this.setExpression(pick.exp, 3500);
      this.playSpecialMotion(pick.motionIdx);
      this.showReactionBadge(pick.label);
    } else {
      // BODY / POSE ZONE: Peace sign or Photo pose + camera pose motion (motion 1)
      const bodyReactions = [
        { exp: "Peace sign", label: "Peace sign!", motionIdx: 0 },
        { exp: "Photo pose", label: "Say cheese! (Photo pose)", motionIdx: 1 },
      ];
      const pick =
        bodyReactions[Math.floor(Math.random() * bodyReactions.length)];
      this.setExpression(pick.exp, 3500);
      this.playSpecialMotion(pick.motionIdx);
      this.showReactionBadge(pick.label);
    }
  }

  bindStageControls() {
    let isPointerDown = false;
    let hasDragged = false;
    let downX = 0;
    let downY = 0;
    let startOffsetX = 0;
    let startOffsetY = 0;

    // Distinguish between a quick Tap (touch reaction) and a Drag (reposition)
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

      // Only start dragging if mouse moved more than 6 pixels
      if (!hasDragged && Math.hypot(dx, dy) > 6) {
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

    window.addEventListener("pointerup", (e) => {
      if (!isPointerDown) return;
      isPointerDown = false;

      if (!hasDragged) {
        this.handleModelTap(e.clientX, e.clientY);
      }
    });

    // Scale & Height Sliders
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

    // Custom Background Image Loader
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

  // -----------------------------------------------------------------------
  // 6. UI OVERLAY & BADGE HELPERS
  // -----------------------------------------------------------------------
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
