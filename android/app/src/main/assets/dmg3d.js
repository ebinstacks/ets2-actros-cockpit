/* ==========================================================================
   ETS2 3D Vehicle Diagnostic Viewer — High-Detail CAD + F1 Thermal Edition
   - Custom GLSL Fresnel X-Ray rim-glow shader (matches R&D holo look, 60fps!)
   - Multi-part sculpted truck cab (recessed grille, LED headlamps, wipers,
     curved mirrors, roof aero spoiler, air horns, seats, steering wheel!)
   - LatheGeometry rounded-shoulder tires, 10-lug rims, glowing brake discs
   - Aero side skirts, fuel tanks, catwalk, air hoses, mudflaps, fenders
   - Corrugated semi-trailer with underrun guards, barn-door bars & palletized
     wrapped cargo stacks on real wooden pallet decks!
   - Exact live wheel count, spacing, radius, liftable axles & steering from
     RenCloud SCSTelemetry (zero lag, rebuilds ONLY when vehicle changes!)
   ========================================================================== */
(function () {
  "use strict";

  const BRAND_PRESETS = {
    scania: { id: "scania", label: "SCANIA", cabLen: 2.38, cabH: 3.12, roofH: 0.72, roofSlope: 0.56, cabZ: 2.28, grilleCols: 6, longNose: false, mirrorCam: false },
    mercedes: { id: "mercedes", label: "ACTROS", cabLen: 2.34, cabH: 3.06, roofH: 0.68, roofSlope: 0.62, cabZ: 2.28, grilleCols: 4, longNose: false, mirrorCam: true },
    volvo: { id: "volvo", label: "VOLVO FH", cabLen: 2.36, cabH: 3.08, roofH: 0.70, roofSlope: 0.68, cabZ: 2.28, grilleCols: 4, longNose: false, mirrorCam: false },
    daf: { id: "daf", label: "DAF XG", cabLen: 2.52, cabH: 3.12, roofH: 0.74, roofSlope: 0.64, cabZ: 2.32, grilleCols: 5, longNose: false, mirrorCam: true },
    man: { id: "man", label: "MAN TGX", cabLen: 2.34, cabH: 3.02, roofH: 0.64, roofSlope: 0.58, cabZ: 2.28, grilleCols: 3, longNose: false, mirrorCam: false },
    renault: { id: "renault", label: "RENAULT T", cabLen: 2.36, cabH: 3.06, roofH: 0.68, roofSlope: 0.60, cabZ: 2.28, grilleCols: 4, longNose: false, mirrorCam: false },
    iveco: { id: "iveco", label: "IVECO S-WAY", cabLen: 2.36, cabH: 3.04, roofH: 0.70, roofSlope: 0.66, cabZ: 2.28, grilleCols: 6, longNose: false, mirrorCam: false },
    conventional: { id: "conventional", label: "CONVENTIONAL", cabLen: 2.08, cabH: 2.80, roofH: 0.74, roofSlope: 0.66, cabZ: 0.96, grilleCols: 7, longNose: true, mirrorCam: false },
  };

  function detectBrandPreset(brand, name) {
    const s = `${brand || ""} ${name || ""}`.toLowerCase();
    if (s.includes("mercedes") || s.includes("actros") || s.includes("benz")) return "mercedes";
    if (s.includes("volvo") && !s.includes("vnl")) return "volvo";
    if (s.includes("daf")) return "daf";
    if (s.includes("man ") || s.includes("tgx") || s === "man") return "man";
    if (s.includes("renault")) return "renault";
    if (s.includes("iveco") || s.includes("stralis") || s.includes("s-way")) return "iveco";
    if (
      s.includes("kenworth") || s.includes("peterbilt") || s.includes("freightliner") ||
      s.includes("mack") || s.includes("western star") || s.includes("international") ||
      s.includes("vnl") || s.includes("w900") || s.includes("389") || s.includes("lonestar")
    ) return "conventional";
    return "scania";
  }

  const THERMAL_STOPS = [
    [0,  [0x0e, 0xa5, 0xe9]], // sapphire cyan
    [3,  [0x10, 0xb9, 0x81]], // emerald
    [6,  [0x4a, 0xde, 0x80]], // bright green
    [10, [0xf5, 0x9e, 0x0b]], // vivid amber
    [18, [0xf9, 0x73, 0x16]], // fiery orange
    [32, [0xef, 0x44, 0x44]], // crimson red
  ];

  function thermalColorHex(pct) {
    const v = Math.max(0, Math.min(50, Number(pct) || 0));
    let a = THERMAL_STOPS[0];
    let b = THERMAL_STOPS[THERMAL_STOPS.length - 1];
    for (let i = 0; i < THERMAL_STOPS.length - 1; i++) {
      if (v >= THERMAL_STOPS[i][0] && v <= THERMAL_STOPS[i + 1][0]) {
        a = THERMAL_STOPS[i]; b = THERMAL_STOPS[i + 1]; break;
      }
    }
    const t = b[0] === a[0] ? 0 : (v - a[0]) / (b[0] - a[0]);
    const r = Math.round(a[1][0] + (b[1][0] - a[1][0]) * t);
    const g = Math.round(a[1][1] + (b[1][1] - a[1][1]) * t);
    const bl = Math.round(a[1][2] + (b[1][2] - a[1][2]) * t);
    return (r << 16) | (g << 8) | bl;
  }

  function thermalColorCss(pct) {
    return "#" + thermalColorHex(pct).toString(16).padStart(6, "0");
  }

  // Smooth translucent Fresnel holographic shell material (gives authentic glowing rounded rim!)
  function makeFresnelMat(hex, coreAlpha, rimPow, rimGain) {
    return new THREE.ShaderMaterial({
      uniforms: {
        uColor: { value: new THREE.Color(hex) },
        uCoreAlpha: { value: coreAlpha },
        uRimPow: { value: rimPow },
        uRimGain: { value: rimGain },
      },
      vertexShader: `
        varying vec3 vNormal;
        varying vec3 vViewPos;
        void main() {
          vec4 mvPos = modelViewMatrix * vec4(position, 1.0);
          vViewPos = -mvPos.xyz;
          vNormal = normalize(normalMatrix * normal);
          gl_Position = projectionMatrix * mvPos;
        }
      `,
      fragmentShader: `
        uniform vec3 uColor;
        uniform float uCoreAlpha;
        uniform float uRimPow;
        uniform float uRimGain;
        varying vec3 vNormal;
        varying vec3 vViewPos;
        void main() {
          vec3 N = normalize(vNormal);
          vec3 V = normalize(vViewPos);
          float fres = pow(1.0 - abs(dot(N, V)), uRimPow);
          float alpha = clamp(uCoreAlpha + fres * uRimGain, 0.0, 0.92);
          vec3 col = mix(uColor * 0.55, uColor * 1.45 + vec3(0.18), fres);
          gl_FragColor = vec4(col, alpha);
        }
      `,
      transparent: true,
      depthWrite: false,
      side: THREE.FrontSide,
      blending: THREE.NormalBlending,
    });
  }

  // Soft vertical glowing laser scan gradient sheet
  function makeScanShaderMat() {
    return new THREE.ShaderMaterial({
      uniforms: { uColor: { value: new THREE.Color(0x22d3ee) } },
      vertexShader: `
        varying vec2 vUv;
        void main() {
          vUv = uv;
          gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
        }
      `,
      fragmentShader: `
        uniform vec3 uColor;
        varying vec2 vUv;
        void main() {
          float edgeX = pow(1.0 - abs(vUv.x - 0.5) * 2.0, 1.4);
          float edgeY = smoothstep(0.0, 0.14, vUv.y) * smoothstep(1.0, 0.86, vUv.y);
          float core = smoothstep(0.08, 0.0, abs(vUv.x - 0.5)) * 0.35;
          float a = (0.14 + core) * edgeX * edgeY;
          gl_FragColor = vec4(uColor * 1.4 + vec3(0.15), a);
        }
      `,
      transparent: true,
      depthWrite: false,
      side: THREE.DoubleSide,
      blending: THREE.AdditiveBlending,
    });
  }

  function extrudeProfile(points, width, bevelThick, bevelSize, bevelSegs) {
    const shape = new THREE.Shape();
    shape.moveTo(points[0][0], points[0][1]);
    for (let i = 1; i < points.length; i++) shape.lineTo(points[i][0], points[i][1]);
    shape.closePath();
    const hasBevel = bevelThick > 0;
    const geom = new THREE.ExtrudeGeometry(shape, {
      depth: width,
      bevelEnabled: hasBevel,
      bevelThickness: bevelThick || 0,
      bevelSize: bevelSize || 0,
      bevelSegments: bevelSegs || 2,
    });
    geom.translate(0, 0, -width / 2);
    geom.rotateY(-Math.PI / 2);
    geom.computeVertexNormals();
    return geom;
  }

  // Smooth rounded-shoulder heavy truck tire via LatheGeometry
  function makeTireGeometry(radius, width) {
    const hw = width / 2;
    const rIn = radius * 0.56;
    const pts = [
      new THREE.Vector2(rIn, -hw * 0.90),
      new THREE.Vector2(radius * 0.82, -hw),
      new THREE.Vector2(radius * 0.96, -hw * 0.94),
      new THREE.Vector2(radius, -hw * 0.78),
      new THREE.Vector2(radius, hw * 0.78),
      new THREE.Vector2(radius * 0.96, hw * 0.94),
      new THREE.Vector2(radius * 0.82, hw),
      new THREE.Vector2(rIn, hw * 0.90),
      new THREE.Vector2(rIn, -hw * 0.90),
    ];
    const g = new THREE.LatheGeometry(pts, 28);
    g.rotateZ(Math.PI / 2);
    g.computeVertexNormals();
    return g;
  }

  const DEFAULT_TRUCK_WHEELS = [
    [-1.06, 0.54, -2.52, 0.54, 0, 0, 0.16, 0, 0, 1],
    [1.06, 0.54, -2.52, 0.54, 0, 0, 0.16, 0, 0, 1],
    [-1.02, 0.54, 0.65, 0.54, 0, 0, 0.16, 0, 1, 0],
    [1.02, 0.54, 0.65, 0.54, 0, 0, 0.16, 0, 1, 0],
    [-1.02, 0.54, 1.85, 0.54, 0, 0, 0.18, 1, 0, 0],
    [1.02, 0.54, 1.85, 0.54, 0, 0, 0.18, 1, 0, 0],
  ];

  const DEFAULT_TRL_WHEELS = [
    [-1.06, 0.49, 0.15, 0.49, 0, 0, 0.16, 0, 0, 0],
    [1.06, 0.49, 0.15, 0.49, 0, 0, 0.16, 0, 0, 0],
    [-1.06, 0.49, 1.08, 0.49, 0, 0, 0.16, 0, 0, 0],
    [1.06, 0.49, 1.08, 0.49, 0, 0, 0.16, 0, 0, 0],
    [-1.06, 0.49, 2.00, 0.49, 0, 0, 0.16, 1, 0, 0],
    [1.06, 0.49, 2.00, 0.49, 0, 0, 0.16, 1, 0, 0],
  ];

  class TruckDmg3D {
    constructor(canvas, onCallouts) {
      this.canvas = canvas;
      this.onCallouts = typeof onCallouts === "function" ? onCallouts : null;
      this.ready = false;
      this.active = false;
      this.xray = true;
      this.scanEnabled = true;
      this.autoRotate = true;
      this.currentSig = "";
      this.trailerAttached = false;
      this.rafId = null;
      this.lastFrame = 0;

      this.target = new THREE.Vector3(0, 1.65, 0.85);
      this.yaw = 0.62;
      this.pitch = 0.24;
      this.dist = 9.6;
      this.goalYaw = this.yaw;
      this.goalPitch = this.pitch;
      this.goalDist = this.dist;
      this.dragging = false;
      this.lastPtrX = 0;
      this.lastPtrY = 0;
      this.lastInteract = 0;
      this.pinchStartDist = 0;
      this.pinchStartCamDist = 9.6;

      this.wear = { eng: 0, trn: 0, cab: 0, chs: 0, whl: 0, tbd: 0, tch: 0, twh: 0, crg: 0 };
      this.trlAngleRad = 0;
      this.truckWheelObjs = [];
      this.trlWheelObjs = [];

      this.mats = {};
      this.edgeMats = {};
      this.trailerPivot = null;
      this.truckRoot = null;
      this.scanGroup = null;
      this.floorGroup = null;
      this.anchors = {};
      this._projVec = new THREE.Vector3();
      this._calloutTimer = 0;
      this._zScanMin = -2.6;
      this._zScanMax = 3.9;

      this._init();
    }

    _init() {
      if (typeof THREE === "undefined" || !this.canvas) return;
      this.renderer = new THREE.WebGLRenderer({
        canvas: this.canvas,
        antialias: true,
        alpha: true,
        powerPreference: "high-performance",
      });
      this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.5));
      this.renderer.outputEncoding = THREE.sRGBEncoding;
      this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
      this.renderer.toneMappingExposure = 1.18;
      this.renderer.setClearColor(0x000000, 0);

      this.scene = new THREE.Scene();
      this.camera = new THREE.PerspectiveCamera(33, 1.6, 0.2, 120);

      this.scene.add(new THREE.HemisphereLight(0xdbeafe, 0x030712, 0.72));
      const key = new THREE.DirectionalLight(0xffffff, 1.3);
      key.position.set(10, 14, 12); this.scene.add(key);
      const rim = new THREE.DirectionalLight(0x22d3ee, 1.45);
      rim.position.set(-10, 7, -10); this.scene.add(rim);
      const warmUnder = new THREE.PointLight(0x0ea5e9, 0.85, 28);
      warmUnder.position.set(0, 0.3, 0); this.scene.add(warmUnder);

      this._buildFloor();
      this._buildLaserScanner();
      this._initMaterials();
      this._buildVehicle("scania", DEFAULT_TRUCK_WHEELS, [0, 1, 1.25], DEFAULT_TRL_WHEELS, [0, 1, -5.2]);
      this._bindControls();
      this.resize();
      this.ready = true;
    }

    _buildFloor() {
      const fg = new THREE.Group();
      this.floorGroup = fg;
      const grid = new THREE.GridHelper(32, 32, 0x0c3c66, 0x071a30);
      grid.material.transparent = true; grid.material.opacity = 0.42;
      fg.add(grid);

      const axGeo = new THREE.BufferGeometry().setFromPoints([
        new THREE.Vector3(-8.5, 0.012, 0), new THREE.Vector3(8.5, 0.012, 0),
        new THREE.Vector3(0, 0.012, -9.5), new THREE.Vector3(0, 0.012, 8.5),
      ]);
      fg.add(new THREE.LineSegments(axGeo, new THREE.LineBasicMaterial({ color: 0x22d3ee, transparent: true, opacity: 0.25 })));
      fg.position.z = 0.85;
      this.scene.add(fg);
    }

    _buildLaserScanner() {
      const grp = new THREE.Group();
      this.scanGroup = grp;
      const planeGeo = new THREE.PlaneGeometry(3.8, 4.75);
      const sheet = new THREE.Mesh(planeGeo, makeScanShaderMat());
      sheet.position.y = 2.38; sheet.renderOrder = 10;
      grp.add(sheet);

      const frame = new THREE.LineSegments(new THREE.EdgesGeometry(planeGeo), new THREE.LineBasicMaterial({
        color: 0x7dd3fc, transparent: true, opacity: 0.90, blending: THREE.AdditiveBlending,
      }));
      frame.position.y = 2.38; frame.renderOrder = 11;
      grp.add(frame);

      const floorBeam = new THREE.Mesh(
        new THREE.PlaneGeometry(3.9, 0.50),
        new THREE.MeshBasicMaterial({ color: 0x22d3ee, transparent: true, opacity: 0.28, side: THREE.DoubleSide, blending: THREE.AdditiveBlending, depthWrite: false })
      );
      floorBeam.rotation.x = -Math.PI / 2; floorBeam.position.y = 0.025;
      grp.add(floorBeam);
      this.scene.add(grp);
    }

    _makeZoneMat(opacity, metalness, roughness, emissiveInt) {
      return new THREE.MeshStandardMaterial({
        color: 0x0ea5e9, emissive: 0x0ea5e9, emissiveIntensity: emissiveInt,
        metalness, roughness, transparent: opacity < 0.99, opacity, depthWrite: opacity > 0.65,
      });
    }

    _initMaterials() {
      this.mats = {
        eng: this._makeZoneMat(1.0, 0.72, 0.24, 0.68),
        trn: this._makeZoneMat(1.0, 0.72, 0.26, 0.58),
        chs: this._makeZoneMat(0.95, 0.62, 0.36, 0.16),
        whl: this._makeZoneMat(1.0, 0.65, 0.20, 0.78),
        tch: this._makeZoneMat(0.95, 0.62, 0.36, 0.16),
        twh: this._makeZoneMat(1.0, 0.65, 0.20, 0.72),
        crg: this._makeZoneMat(0.68, 0.18, 0.42, 0.42),

        // Fresnel holographic glass shells (authentic edge glow!)
        cabShell: makeFresnelMat(0x22d3ee, 0.08, 2.2, 0.78),
        cabSolid: this._makeZoneMat(0.94, 0.55, 0.28, 0.12),
        trlShell: makeFresnelMat(0x22d3ee, 0.06, 2.4, 0.62),
        trlSolid: this._makeZoneMat(0.94, 0.48, 0.32, 0.10),

        // Realistic dark tire rubber & trims
        rubber: new THREE.MeshStandardMaterial({ color: 0x101622, metalness: 0.12, roughness: 0.84 }),
        skirtFresnel: makeFresnelMat(0x38bdf8, 0.14, 2.2, 0.68),
        glass: makeFresnelMat(0x38bdf8, 0.18, 1.8, 0.58),
        chrome: new THREE.MeshStandardMaterial({ color: 0xe2e8f0, metalness: 0.94, roughness: 0.16 }),
        darkMetal: new THREE.MeshStandardMaterial({ color: 0x0b1220, metalness: 0.68, roughness: 0.38 }),
        palletWood: new THREE.MeshStandardMaterial({ color: 0x1e293b, metalness: 0.25, roughness: 0.72 }),
        headlight: new THREE.MeshBasicMaterial({ color: 0xf0f9ff }),
        taillight: new THREE.MeshBasicMaterial({ color: 0xef4444 }),
        amberLed: new THREE.MeshBasicMaterial({ color: 0xf59e0b }),
        liftedHalo: new THREE.MeshBasicMaterial({ color: 0x22d3ee, transparent: true, opacity: 0.88, side: THREE.DoubleSide }),
      };

      this.edgeMats = {
        cab: new THREE.LineBasicMaterial({ color: 0x38bdf8, transparent: true, opacity: 0.78 }),
        tbd: new THREE.LineBasicMaterial({ color: 0x22d3ee, transparent: true, opacity: 0.62 }),
        crg: new THREE.LineBasicMaterial({ color: 0x34d399, transparent: true, opacity: 0.72 }),
        chs: new THREE.LineBasicMaterial({ color: 0x38bdf8, transparent: true, opacity: 0.42 }),
        trim: new THREE.LineBasicMaterial({ color: 0x67e8f9, transparent: true, opacity: 0.50 }),
        whl: new THREE.LineBasicMaterial({ color: 0x38bdf8, transparent: true, opacity: 0.65 }),
        twh: new THREE.LineBasicMaterial({ color: 0x38bdf8, transparent: true, opacity: 0.65 }),
      };
    }

    _disposeGroup(grp) {
      if (!grp) return;
      const shared = new Set([...Object.values(this.mats), ...Object.values(this.edgeMats)]);
      grp.traverse((obj) => {
        if (obj.geometry) obj.geometry.dispose();
        if (obj.material && !shared.has(obj.material)) obj.material.dispose();
      });
    }

    _makeWheel(radius, width, zoneMat, edgeMat, liftable) {
      const wg = new THREE.Group();
      // Rounded-shoulder realistic tire via LatheGeometry
      const tire = new THREE.Mesh(makeTireGeometry(radius, width), this.mats.rubber);
      wg.add(tire);

      // Blazing outer sidewall + bead thermal glow ring
      const beadGeo = new THREE.TorusGeometry(radius * 0.86, 0.024, 8, 28);
      beadGeo.rotateY(Math.PI / 2);
      const bOut = new THREE.Mesh(beadGeo, zoneMat); bOut.position.x = width / 2 + 0.008; wg.add(bOut);
      const bIn = new THREE.Mesh(beadGeo, zoneMat); bIn.position.x = -(width / 2 + 0.008); wg.add(bIn);

      // Glowing inner rim halo + brake disc glow!
      const rimGlowGeo = new THREE.TorusGeometry(radius * 0.56, 0.036, 10, 24);
      rimGlowGeo.rotateY(Math.PI / 2);
      const rOut = new THREE.Mesh(rimGlowGeo, zoneMat); rOut.position.x = width / 2 + 0.015; wg.add(rOut);
      const rIn = new THREE.Mesh(rimGlowGeo, zoneMat); rIn.position.x = -(width / 2 + 0.015); wg.add(rIn);

      // Deep-dish metallic rim barrel
      const dishGeo = new THREE.CylinderGeometry(radius * 0.54, radius * 0.54, width * 0.86, 20);
      dishGeo.rotateZ(Math.PI / 2);
      wg.add(new THREE.Mesh(dishGeo, this.mats.darkMetal));

      // Glowing brake disc inside wheel
      const discGeo = new THREE.CylinderGeometry(radius * 0.42, radius * 0.42, width * 0.20, 18);
      discGeo.rotateZ(Math.PI / 2);
      wg.add(new THREE.Mesh(discGeo, zoneMat));

      // 10-lug hub bolts ring
      const hubGeo = new THREE.CylinderGeometry(radius * 0.20, radius * 0.22, width + 0.04, 14);
      hubGeo.rotateZ(Math.PI / 2);
      wg.add(new THREE.Mesh(hubGeo, zoneMat));

      let liftedRing = null;
      if (liftable) {
        liftedRing = new THREE.Mesh(
          new THREE.RingGeometry(radius * 0.36, radius * 0.56, 24),
          this.mats.liftedHalo
        );
        liftedRing.rotation.x = -Math.PI / 2;
        liftedRing.position.y = -radius - 0.025;
        liftedRing.visible = false;
        wg.add(liftedRing);
      }
      return { wg, liftedRing };
    }

    _addMesh(parent, geom, x, y, z, mat, edgeMat, renderOrder, edgeAngle) {
      const m = new THREE.Mesh(geom, mat);
      m.position.set(x, y, z);
      if (renderOrder) m.renderOrder = renderOrder;
      parent.add(m);
      if (edgeMat) {
        const lines = new THREE.LineSegments(new THREE.EdgesGeometry(geom, edgeAngle || 18), edgeMat);
        lines.position.set(x, y, z);
        if (renderOrder) lines.renderOrder = renderOrder + 1;
        parent.add(lines);
      }
      return m;
    }

    _buildVehicle(presetKey, truckWheels, truckHook, trlWheels, trlHook) {
      if (this.truckRoot) {
        this.scene.remove(this.truckRoot);
        this._disposeGroup(this.truckRoot);
      }
      this.truckWheelObjs = [];
      this.trlWheelObjs = [];
      this._shellMeshes = { cab: [], trl: [] };

      const tw = (Array.isArray(truckWheels) && truckWheels.length >= 4) ? truckWheels : DEFAULT_TRUCK_WHEELS;
      const trw = (Array.isArray(trlWheels) && trlWheels.length >= 2) ? trlWheels : DEFAULT_TRL_WHEELS;

      let minZ = 99, maxZ = -99;
      for (const w of tw) {
        const tz = -Number(w[2] || 0);
        if (tz < minZ) minZ = tz;
        if (tz > maxZ) maxZ = tz;
      }
      const p = BRAND_PRESETS[presetKey] || BRAND_PRESETS.scania;
      const root = new THREE.Group();
      this.truckRoot = root;

      const frameFront = Math.max(3.48, maxZ + 0.96);
      const frameRear = Math.min(-2.15, minZ - 0.65);
      const frameLen = frameFront - frameRear;
      const frameMidZ = (frameFront + frameRear) / 2;
      const hookZ = (Array.isArray(truckHook) && Math.abs(truckHook[2]) > 0.1) ? -truckHook[2] : (minZ + 0.55);

      // -------------------- 1. CHASSIS, AERO SKIRTS, TANKS & CATWALK --------------------
      const chs = new THREE.Group();
      [-0.44, 0.44].forEach((rx) => this._addMesh(chs, new THREE.BoxGeometry(0.14, 0.24, frameLen), rx, 0.84, frameMidZ, this.mats.chs, this.edgeMats.chs));
      for (let cz = frameRear + 0.45; cz < frameFront - 0.2; cz += 1.2) {
        this._addMesh(chs, new THREE.BoxGeometry(0.86, 0.16, 0.13), 0, 0.82, cz, this.mats.chs, null);
      }

      // Aluminum catwalk deck plate behind cab
      this._addMesh(chs, new THREE.BoxGeometry(1.76, 0.05, 1.35), 0, 1.00, frameFront - 2.95, this.mats.darkMetal, this.edgeMats.chs);

      // Sculpted Aero Side Skirts between steer & rear drive axles
      const skStart = Math.max(minZ + 0.78, -0.15);
      const skEnd = maxZ - 0.72;
      if (skEnd - skStart > 0.7) {
        const skLen = skEnd - skStart;
        const skZ = (skStart + skEnd) / 2;
        [-1.12, 1.12].forEach((sx) => {
          this._addMesh(chs, new THREE.BoxGeometry(0.14, 0.72, skLen), sx, 0.72, skZ, this.mats.skirtFresnel, this.edgeMats.trim, 2, 18);
          // Fuel tank peeking behind skirt
          const tank = new THREE.Mesh(new THREE.CylinderGeometry(0.28, 0.28, skLen * 0.86, 16), this.mats.chs);
          tank.rotation.x = Math.PI / 2; tank.scale.set(0.88, 1.0, 1.08);
          tank.position.set(sx * 0.78, 0.76, skZ); chs.add(tank);
          // Chrome tank straps
          [-0.3, 0.3].forEach((f) => {
            const st = new THREE.Mesh(new THREE.BoxGeometry(0.46, 0.62, 0.05), this.mats.chrome);
            st.position.set(sx * 0.78, 0.76, skZ + skLen * f); chs.add(st);
          });
        });
      }

      // Fifth-wheel coupling + dual coiled air lines from back of cab
      const fw = new THREE.Mesh(new THREE.CylinderGeometry(0.56, 0.64, 0.14, 24), this.mats.darkMetal);
      fw.position.set(0, 1.08, hookZ); chs.add(fw);
      this._addMesh(chs, new THREE.CylinderGeometry(0.09, 0.09, 0.45, 10), -0.18, 1.38, hookZ + 1.05, this.mats.amberLed, null);
      this._addMesh(chs, new THREE.CylinderGeometry(0.09, 0.09, 0.45, 10), 0.18, 1.38, hookZ + 1.05, this.mats.headlight, null);

      // Curved rear drive wheel fenders + mudflaps
      const rearSpan = Math.max(1.2, (tw.length >= 6 ? 2.45 : 1.25));
      const fProfile = [
        [-rearSpan / 2, 0.68], [-rearSpan / 2, 1.08], [-rearSpan / 2 + 0.24, 1.18],
        [rearSpan / 2 - 0.24, 1.18], [rearSpan / 2, 1.08], [rearSpan / 2, 0.68],
        [rearSpan / 2 - 0.10, 0.68], [rearSpan / 2 - 0.10, 1.00], [rearSpan / 2 - 0.28, 1.09],
        [-rearSpan / 2 + 0.28, 1.09], [-rearSpan / 2 + 0.10, 1.00], [-rearSpan / 2 + 0.10, 0.68],
      ];
      [-1.02, 1.02].forEach((fx) => {
        const fm = new THREE.Mesh(extrudeProfile(fProfile, 0.54, 0, 0, 1), this.mats.darkMetal);
        fm.position.set(fx, 0, (minZ + Math.min(0.65, minZ + 1.25)) / 2 - (tw.length >= 6 ? 0.0 : 0.25));
        chs.add(fm);
      });

      // Heavy rear bumper bar + taillights
      this._addMesh(chs, new THREE.BoxGeometry(2.26, 0.18, 0.14), 0, 0.72, frameRear - 0.06, this.mats.darkMetal, this.edgeMats.chs);
      [-0.88, 0.88].forEach((tx) => this._addMesh(chs, new THREE.BoxGeometry(0.34, 0.12, 0.06), tx, 0.72, frameRear - 0.14, this.mats.taillight, null));
      root.add(chs);

      // -------------------- 2. DETAILED V8 ENGINE + TWIN TURBOS --------------------
      const engZ = p.longNose ? (frameFront - 1.28) : (frameFront - 1.06);
      const eng = new THREE.Group();
      this._addMesh(eng, new THREE.BoxGeometry(0.80, 0.68, 1.26), 0, 1.26, engZ, this.mats.eng, this.edgeMats.crg, 1, 22);
      [-0.34, 0.34].forEach((vx) => {
        const bank = new THREE.Mesh(new THREE.BoxGeometry(0.28, 0.28, 1.18), this.mats.eng);
        bank.position.set(vx, 1.66, engZ); bank.rotation.z = vx > 0 ? -0.45 : 0.45; eng.add(bank);
        // Exhaust header ribs
        const pipe = new THREE.Mesh(new THREE.CylinderGeometry(0.065, 0.065, 1.0, 10), this.mats.chrome);
        pipe.rotation.x = Math.PI / 2; pipe.position.set(vx * 1.45, 1.48, engZ); eng.add(pipe);
      });
      // Ribbed front radiator + cooling fan shroud
      this._addMesh(eng, new THREE.BoxGeometry(1.12, 0.86, 0.14), 0, 1.32, engZ + 0.78, this.mats.eng, this.edgeMats.crg, 1);
      const fan = new THREE.Mesh(new THREE.TorusGeometry(0.34, 0.04, 8, 20), this.mats.eng);
      fan.position.set(0, 1.30, engZ + 0.86); eng.add(fan);
      [-0.22, 0.22].forEach((tx) => {
        const tb = new THREE.Mesh(new THREE.CylinderGeometry(0.14, 0.14, 0.28, 12), this.mats.chrome);
        tb.rotation.z = Math.PI / 2; tb.position.set(tx, 1.88, engZ - 0.16); eng.add(tb);
      });
      root.add(eng);

      // -------------------- 3. TRANSMISSION & DRIVESHAFT --------------------
      const trn = new THREE.Group();
      const gbxZ = engZ - 1.24;
      const bell = new THREE.Mesh(new THREE.CylinderGeometry(0.32, 0.26, 0.34, 16), this.mats.trn);
      bell.rotation.x = Math.PI / 2; bell.position.set(0, 0.96, gbxZ + 0.44); trn.add(bell);
      this._addMesh(trn, new THREE.BoxGeometry(0.54, 0.46, 0.86), 0, 0.94, gbxZ - 0.08, this.mats.trn, this.edgeMats.chs);
      const dsLen = Math.max(1.2, (gbxZ - 0.45) - minZ);
      const ds = new THREE.Mesh(new THREE.CylinderGeometry(0.075, 0.075, dsLen, 12), this.mats.trn);
      ds.rotation.x = Math.PI / 2; ds.position.set(0, 0.72, gbxZ - 0.45 - dsLen / 2); trn.add(ds);
      root.add(trn);

      // -------------------- 4. MULTI-PART SCULPTED CABIN --------------------
      const cab = new THREE.Group();
      const cabOffsetZ = (frameFront + 0.02) - (p.longNose ? 3.96 : (p.cabZ + p.cabLen / 2));
      cab.position.z = cabOffsetZ;

      if (p.longNose) {
        const hoodProfile = [[1.82, 1.00], [3.86, 1.00], [3.88, 1.88], [3.70, 2.00], [1.82, 2.12]];
        const hm = this._addMesh(cab, extrudeProfile(hoodProfile, 1.48, 0.08, 0.06, 3), 0, 0, 0, this.mats.cabShell, this.edgeMats.cab, 3, 20);
        this._shellMeshes.cab.push(hm);
        this._addMesh(cab, new THREE.BoxGeometry(1.28, 1.00, 0.09), 0, 1.50, 3.92, this.mats.chrome, null, 2);
        const sleeperProfile = [[-0.08, 1.00], [1.96, 1.00], [1.96, 2.48], [1.62, 2.86], [1.24, 3.52], [0.06, 3.52], [-0.08, 3.36]];
        const sm = this._addMesh(cab, extrudeProfile(sleeperProfile, 2.34, 0.08, 0.06, 3), 0, 0, 0, this.mats.cabShell, this.edgeMats.cab, 3, 20);
        this._shellMeshes.cab.push(sm);
        const ws = new THREE.Mesh(new THREE.BoxGeometry(1.96, 0.56, 0.07), this.mats.glass);
        ws.position.set(0, 2.28, 2.00); ws.rotation.x = -0.10; ws.renderOrder = 4; cab.add(ws);
        [-1.25, 1.25].forEach((sx) => {
          const stk = new THREE.Mesh(new THREE.CylinderGeometry(0.08, 0.08, 2.95, 14), this.mats.chrome);
          stk.position.set(sx, 2.46, 1.48); cab.add(stk);
          const ac = new THREE.Mesh(new THREE.CylinderGeometry(0.16, 0.16, 0.58, 14), this.mats.chrome);
          ac.position.set(sx * 0.85, 1.56, 2.12); cab.add(ac);
        });
      } else {
        const zBack = p.cabZ - p.cabLen / 2;
        const zFront = p.cabZ + p.cabLen / 2;
        const roofTop = p.cabH + p.roofH * 0.74;

        // Sculpted beveled COE cab profile (sweeping raked nose & curved aerodynamic dome!)
        const cabProfile = [
          [zBack, 0.96],
          [zFront + 0.04, 0.96],
          [zFront + 0.10, 1.45],
          [zFront + 0.06, p.cabH - 1.05],
          [zFront - 0.12, p.cabH - 0.12],
          [zFront - 0.36, roofTop - 0.16],
          [zFront - p.roofSlope - 0.16, roofTop],
          [zBack + 0.08, roofTop + 0.04],
          [zBack - 0.04, roofTop - 0.12],
          [zBack - 0.02, 1.55],
        ];
        const cm = this._addMesh(cab, extrudeProfile(cabProfile, 2.34, 0.09, 0.07, 3), 0, 0, 0, this.mats.cabShell, this.edgeMats.cab, 3, 22);
        this._shellMeshes.cab.push(cm);

        // Side aerodynamic cab extender wings framing trailer gap
        [-1.22, 1.22].forEach((ex) => {
          const ext = this._addMesh(cab, new THREE.BoxGeometry(0.08, roofTop - 1.15, 0.42), ex, 1.05 + (roofTop - 1.15) / 2, zBack - 0.18, this.mats.cabShell, this.edgeMats.cab, 3);
          this._shellMeshes.cab.push(ext);
        });

        // Detailed front bumper skirt + lower intake + LED headlamps + fog lamps
        this._addMesh(cab, new THREE.BoxGeometry(2.48, 0.56, 0.34), 0, 0.68, zFront + 0.08, this.mats.skirtFresnel, this.edgeMats.cab, 3);
        this._addMesh(cab, new THREE.BoxGeometry(1.58, 0.22, 0.08), 0, 0.56, zFront + 0.24, this.mats.darkMetal, this.edgeMats.trim, 4);
        [-0.94, 0.94].forEach((hx) => {
          // Headlight housing + bright DRL strip
          this._addMesh(cab, new THREE.BoxGeometry(0.46, 0.20, 0.08), hx, 0.78, zFront + 0.24, this.mats.headlight, null, 4);
          this._addMesh(cab, new THREE.BoxGeometry(0.24, 0.08, 0.08), hx * 0.96, 0.54, zFront + 0.24, this.mats.amberLed, null, 4);
          // Entry steps
          this._addMesh(cab, new THREE.BoxGeometry(0.14, 0.07, 0.58), hx > 0 ? 1.23 : -1.23, 0.62, zFront - 0.54, this.mats.chrome, null, 4);
          this._addMesh(cab, new THREE.BoxGeometry(0.14, 0.07, 0.58), hx > 0 ? 1.23 : -1.23, 0.88, zFront - 0.54, this.mats.chrome, null, 4);
        });

        // Deeply recessed front V-grille slats (brand-authentic!)
        this._addMesh(cab, new THREE.BoxGeometry(1.74, 1.06, 0.06), 0, 1.54, zFront + 0.14, this.mats.darkMetal, this.edgeMats.trim, 3);
        const gap = 0.96 / (p.grilleCols + 1);
        for (let i = 1; i <= p.grilleCols; i++) {
          const gy = 2.02 - i * gap;
          const wSlat = p.id === "iveco" ? 1.66 - i * 0.10 : (p.id === "renault" ? 1.68 - i * 0.08 : 1.62);
          this._addMesh(cab, new THREE.BoxGeometry(wSlat, 0.055, 0.07), 0, gy, zFront + 0.17, i <= 2 ? this.mats.chrome : this.mats.darkMetal, this.edgeMats.trim, 4);
        }
        if (p.id === "mercedes") {
          const star = new THREE.Mesh(new THREE.TorusGeometry(0.20, 0.032, 10, 24), this.mats.chrome);
          star.position.set(0, 1.72, zFront + 0.21); cab.add(star);
        } else if (p.id === "volvo") {
          const slash = new THREE.Mesh(new THREE.BoxGeometry(1.62, 0.06, 0.07), this.mats.chrome);
          slash.position.set(0, 1.54, zFront + 0.21); slash.rotation.z = 0.44; cab.add(slash);
        }

        // Wraparound windshield + wipers + side windows
        const ws = new THREE.Mesh(new THREE.BoxGeometry(2.26, 0.90, 0.06), this.mats.glass);
        ws.position.set(0, p.cabH - 0.56, zFront + 0.08); ws.rotation.x = -0.14; ws.renderOrder = 4; cab.add(ws);
        [-0.48, 0.40].forEach((wx) => {
          const wip = new THREE.Mesh(new THREE.BoxGeometry(0.68, 0.035, 0.04), this.mats.darkMetal);
          wip.position.set(wx, p.cabH - 0.92, zFront + 0.18); wip.rotation.z = 0.10; cab.add(wip);
        });
        [-1.24, 1.24].forEach((wx) => {
          const sw = new THREE.Mesh(new THREE.BoxGeometry(0.05, 0.72, 1.02), this.mats.glass);
          sw.position.set(wx, p.cabH - 0.62, zFront - 0.62); sw.renderOrder = 4; cab.add(sw);
        });

        // Curved sunvisor + 4 roof marker LEDs + twin chrome air horns
        this._addMesh(cab, new THREE.BoxGeometry(2.40, 0.18, 0.26), 0, p.cabH - 0.02, zFront + 0.04, this.mats.darkMetal, this.edgeMats.cab, 4);
        [-0.78, -0.26, 0.26, 0.78].forEach((lx) => {
          const led = new THREE.Mesh(new THREE.BoxGeometry(0.14, 0.055, 0.05), lx === -0.78 || lx === 0.78 ? this.mats.amberLed : this.mats.headlight);
          led.position.set(lx, roofTop - 0.14, zFront - 0.48); cab.add(led);
        });
        [-0.58, 0.58].forEach((hx) => {
          const horn = new THREE.Mesh(new THREE.CylinderGeometry(0.045, 0.025, 0.48, 10), this.mats.chrome);
          horn.rotation.x = Math.PI / 2; horn.position.set(hx, roofTop + 0.08, zFront - 0.95); cab.add(horn);
        });

        // Twin interior seats + steering wheel visible through X-ray glass!
        [-0.58, 0.58].forEach((sx) => {
          this._addMesh(cab, new THREE.BoxGeometry(0.48, 0.78, 0.18), sx, 2.15, zFront - 0.82, this.mats.darkMetal, this.edgeMats.trim, 2);
        });
        const steerWheel = new THREE.Mesh(new THREE.TorusGeometry(0.20, 0.028, 8, 20), this.mats.chrome);
        steerWheel.position.set(-0.58, 2.22, zFront - 0.28); steerWheel.rotation.x = 0.85; cab.add(steerWheel);

        // Dual-bracket mirrors vs Actros/DAF MirrorCam blades
        if (p.mirrorCam) {
          [-1.40, 1.40].forEach((mx) => this._addMesh(cab, new THREE.BoxGeometry(0.36, 0.09, 0.11), mx, p.cabH - 0.10, zFront - 0.34, this.mats.darkMetal, this.edgeMats.cab, 4));
        } else {
          [-1.42, 1.42].forEach((mx) => {
            this._addMesh(cab, new THREE.BoxGeometry(0.14, 0.58, 0.18), mx, p.cabH - 0.60, zFront - 0.18, this.mats.darkMetal, this.edgeMats.cab, 4);
            this._addMesh(cab, new THREE.BoxGeometry(0.28, 0.04, 0.04), mx * 0.90, p.cabH - 0.36, zFront - 0.18, this.mats.chrome, null, 4);
            this._addMesh(cab, new THREE.BoxGeometry(0.28, 0.04, 0.04), mx * 0.90, p.cabH - 0.82, zFront - 0.18, this.mats.chrome, null, 4);
          });
        }
      }
      root.add(cab);

      // -------------------- 5. EXACT DYNAMIC TRUCK WHEELS --------------------
      const seenAxleZ = [];
      for (const w of tw) {
        const wx = Number(w[0] || 0);
        const wz = -Number(w[2] || 0);
        const wr = Math.max(0.32, Math.min(0.75, Number(w[3] || 0.52)));
        const liftOff = Math.max(0.18, Math.abs(Number(w[6] || 0.18)));
        const liftable = !!w[7];
        const powered = !!w[8];
        const { wg, liftedRing } = this._makeWheel(wr, powered ? 0.52 : 0.36, this.mats.whl, this.edgeMats.whl, liftable);
        wg.position.set(wx, wr, wz); root.add(wg);
        this.truckWheelObjs.push({
          grp: wg, baseY: wr, curLift: 0, targetLift: Number(w[5] || 0),
          liftOff: liftOff * 1.45, curSteer: 0, targetSteer: Number(w[4] || 0) * Math.PI * 2, liftedRing,
        });
        if (!seenAxleZ.some((az) => Math.abs(az - wz) < 0.25)) {
          seenAxleZ.push(wz);
          const ax = new THREE.Mesh(new THREE.CylinderGeometry(0.068, 0.068, Math.abs(wx) * 2, 10), this.mats.darkMetal);
          ax.rotation.z = Math.PI / 2; ax.position.set(0, wr, wz); root.add(ax);
          if (powered) {
            const diff = new THREE.Mesh(new THREE.SphereGeometry(0.24, 14, 12), this.mats.trn);
            diff.position.set(0, wr, wz); root.add(diff);
          }
        }
      }

      // -------------------- 6. CORRUGATED SEMI-TRAILER + REAL PALLET CARGO --------------------
      const tPivot = new THREE.Group();
      tPivot.position.set(0, 0, hookZ);
      this.trailerPivot = tPivot;
      const thZ = (Array.isArray(trlHook) && Math.abs(trlHook[2]) > 0.1) ? -trlHook[2] : 5.2;

      let tMinZ = 99;
      for (const w of trw) {
        const tz = (-Number(w[2] || 0)) - thZ;
        if (tz < tMinZ) tMinZ = tz;
      }
      const trlRear = Math.min(-7.0, tMinZ - 0.85);
      const trlFront = 1.25;
      const trlLen = trlFront - trlRear;
      const trlMidZ = (trlFront + trlRear) / 2;

      // Twin trailer frame I-beams + landing gear + cross braces
      [-0.46, 0.46].forEach((rx) => this._addMesh(tPivot, new THREE.BoxGeometry(0.14, 0.24, trlLen - 0.20), rx, 1.12, trlMidZ, this.mats.tch, this.edgeMats.chs));
      [-0.72, 0.72].forEach((lx) => this._addMesh(tPivot, new THREE.BoxGeometry(0.13, 0.76, 0.13), lx, 0.72, -1.25, this.mats.tch, this.edgeMats.chs));
      // Side underrun guard bars
      [-1.12, 1.12].forEach((sx) => {
        [0.62, 0.82].forEach((sy) => {
          this._addMesh(tPivot, new THREE.BoxGeometry(0.05, 0.07, 2.8), sx, sy, -3.15, this.mats.darkMetal, this.edgeMats.trim);
        });
      });
      // Rear ICC bumper + triple lights + barn door vertical lock bars
      this._addMesh(tPivot, new THREE.BoxGeometry(2.42, 0.18, 0.18), 0, 0.90, trlRear + 0.08, this.mats.darkMetal, this.edgeMats.chs);
      [-0.96, 0.96].forEach((tx) => this._addMesh(tPivot, new THREE.BoxGeometry(0.30, 0.12, 0.05), tx, 0.90, trlRear - 0.03, this.mats.taillight, null));
      [-0.35, 0.35].forEach((bx) => this._addMesh(tPivot, new THREE.CylinderGeometry(0.03, 0.03, 2.55, 8), bx, 2.66, trlRear - 0.03, this.mats.chrome, null));

      // Translucent Fresnel holographic trailer box shell
      const tm = this._addMesh(tPivot, new THREE.BoxGeometry(2.52, 2.76, trlLen), 0, 2.66, trlMidZ, this.mats.trlShell, this.edgeMats.tbd, 5, 20);
      this._shellMeshes.trl.push(tm);

      // Subtle vertical structural rib wireframe lines along both trailer sides
      for (let i = 1; i < 6; i++) {
        const rz = trlFront - (trlLen / 6) * i;
        [-1.265, 1.265].forEach((sx) => {
          const rib = new THREE.BufferGeometry().setFromPoints([
            new THREE.Vector3(sx, 1.28, rz), new THREE.Vector3(sx, 4.04, rz),
          ]);
          tPivot.add(new THREE.Line(rib, this.edgeMats.tbd));
        });
      }

      // Realistic Palletized Cargo Stacks (2 rows x 4 wrapped cargo stacks on real pallet decks!)
      const pCols = [-0.56, 0.56];
      const pRows = [0.22, 0.42, 0.62, 0.80];
      pRows.forEach((rf, ri) => {
        const pz = trlFront - trlLen * rf;
        pCols.forEach((px, ci) => {
          // Thin wooden pallet deck
          this._addMesh(tPivot, new THREE.BoxGeometry(0.96, 0.12, 1.22), px, 1.38, pz, this.mats.palletWood, this.edgeMats.crg, 2);
          // Wrapped cargo crate stack
          const ch = (ri === 0 || ri === 2) ? 1.22 : (ci === 0 ? 0.98 : 1.34);
          this._addMesh(tPivot, new THREE.BoxGeometry(0.90, ch, 1.14), px, 1.44 + ch / 2, pz, this.mats.crg, this.edgeMats.crg, 2, 18);
        });
      });

      // Exact dynamic trailer wheels (supports 1, 2, 3, 4+ axles & trailer lift axles!)
      for (const w of trw) {
        const wx = Number(w[0] || 0);
        const tz = (-Number(w[2] || 0)) - thZ;
        const wr = Math.max(0.30, Math.min(0.70, Number(w[3] || 0.49)));
        const liftOff = Math.max(0.18, Math.abs(Number(w[6] || 0.18)));
        const liftable = !!w[7];
        const { wg, liftedRing } = this._makeWheel(wr, 0.36, this.mats.twh, this.edgeMats.twh, liftable);
        wg.position.set(wx, wr, tz); tPivot.add(wg);
        this.trlWheelObjs.push({
          grp: wg, baseY: wr, curLift: 0, targetLift: Number(w[5] || 0),
          liftOff: liftOff * 1.45, curSteer: 0, targetSteer: Number(w[4] || 0) * Math.PI * 2, liftedRing,
        });
      }

      tPivot.visible = this.trailerAttached;
      root.add(tPivot);
      this.scene.add(root);

      this._zScanMin = this.trailerAttached ? (hookZ + trlRear - 0.4) : (frameRear - 0.4);
      this._zScanMax = frameFront + 0.4;

      this.anchors = {
        eng: new THREE.Vector3(-0.35, 1.72, engZ + 0.35),
        whl: new THREE.Vector3(1.18, 0.54, minZ + 0.65),
        trl: new THREE.Vector3(1.10, 0.52, hookZ + tMinZ + 1.0),
      };

      this.setXray(this.xray);
      this._applyWearColors(0);
    }

    _bindControls() {
      const c = this.canvas;
      const getPtrDist = (e) => (!e.touches || e.touches.length < 2) ? 0 : Math.hypot(e.touches[0].clientX - e.touches[1].clientX, e.touches[0].clientY - e.touches[1].clientY);
      c.addEventListener("pointerdown", (e) => {
        this.dragging = true; this.lastPtrX = e.clientX; this.lastPtrY = e.clientY;
        this.lastInteract = performance.now();
        c.setPointerCapture && c.setPointerCapture(e.pointerId);
      });
      c.addEventListener("pointermove", (e) => {
        if (!this.dragging) return;
        const dx = e.clientX - this.lastPtrX; const dy = e.clientY - this.lastPtrY;
        this.lastPtrX = e.clientX; this.lastPtrY = e.clientY;
        this.goalYaw -= dx * 0.0085;
        this.goalPitch = Math.max(0.06, Math.min(1.38, this.goalPitch + dy * 0.007));
        this.lastInteract = performance.now();
      });
      const endDrag = () => { this.dragging = false; };
      c.addEventListener("pointerup", endDrag); c.addEventListener("pointercancel", endDrag);
      c.addEventListener("wheel", (e) => {
        e.preventDefault(); this.goalDist = Math.max(6.0, Math.min(28.0, this.goalDist + e.deltaY * 0.01));
        this.lastInteract = performance.now();
      }, { passive: false });
      c.addEventListener("touchstart", (e) => {
        if (e.touches.length === 2) { this.dragging = false; this.pinchStartDist = getPtrDist(e); this.pinchStartCamDist = this.goalDist; }
      }, { passive: true });
      c.addEventListener("touchmove", (e) => {
        if (e.touches.length === 2 && this.pinchStartDist > 10) {
          this.goalDist = Math.max(6.0, Math.min(28.0, this.pinchStartCamDist * (this.pinchStartDist / Math.max(10, getPtrDist(e)))));
          this.lastInteract = performance.now();
        }
      }, { passive: true });
    }

    setView(name) {
      this.lastInteract = performance.now();
      if (name === "iso") { this.goalYaw = 0.62; this.goalPitch = 0.24; this.goalDist = this.trailerAttached ? 20.6 : 9.6; }
      else if (name === "front") { this.goalYaw = 0.0; this.goalPitch = 0.14; this.goalDist = this.trailerAttached ? 17.5 : 8.5; }
      else if (name === "side") { this.goalYaw = Math.PI * 0.5; this.goalPitch = 0.11; this.goalDist = this.trailerAttached ? 22.0 : 10.0; }
      else if (name === "rear") { this.goalYaw = Math.PI - 0.18; this.goalPitch = 0.20; this.goalDist = this.trailerAttached ? 20.0 : 9.6; }
    }

    setXray(enabled) {
      this.xray = !!enabled;
      if (!this._shellMeshes) return;
      this._shellMeshes.cab.forEach((m) => { m.material = this.xray ? this.mats.cabShell : this.mats.cabSolid; });
      this._shellMeshes.trl.forEach((m) => { m.material = this.xray ? this.mats.trlShell : this.mats.trlSolid; });
      this.edgeMats.cab.opacity = this.xray ? 0.80 : 0.35;
      this.edgeMats.tbd.opacity = this.xray ? 0.62 : 0.30;
    }

    setScan(enabled) {
      this.scanEnabled = !!enabled;
      if (this.scanGroup) this.scanGroup.visible = this.scanEnabled;
    }

    setAutoRotate(enabled) { this.autoRotate = !!enabled; }

    resize() {
      if (!this.renderer || !this.canvas) return;
      const rect = this.canvas.parentElement ? this.canvas.parentElement.getBoundingClientRect() : this.canvas.getBoundingClientRect();
      const w = Math.max(120, Math.floor(rect.width));
      const h = Math.max(120, Math.floor(rect.height));
      this.renderer.setSize(w, h, false);
      this.camera.aspect = w / h;
      this.camera.updateProjectionMatrix();
      this.viewW = w; this.viewH = h;
    }

    updateTelemetry(d) {
      if (!this.ready || !d) return;
      const presetKey = detectBrandPreset(d.truckBrand, d.truckName);
      const tw = (Array.isArray(d.truckWheels) && d.truckWheels.length >= 4) ? d.truckWheels : DEFAULT_TRUCK_WHEELS;
      const trw = (Array.isArray(d.trlWheels) && d.trlWheels.length >= 2) ? d.trlWheels : DEFAULT_TRL_WHEELS;

      const sig = `${presetKey}|${tw.length}|${trw.length}|${tw.map((x) => `${Math.round(x[2]*10)}:${x[7]}`).join(",")}`;
      if (sig !== this.currentSig) {
        this.currentSig = sig;
        this._buildVehicle(presetKey, tw, d.truckHook, trw, d.trlHook);
      }

      const hasTrl = !!d.trailerAttached;
      if (hasTrl !== this.trailerAttached) {
        this.trailerAttached = hasTrl;
        if (this.trailerPivot) this.trailerPivot.visible = hasTrl;
        this.goalDist = hasTrl ? 20.6 : 9.6;
        this._zScanMin = hasTrl ? -10.5 : -2.6;
      }
      if (this.trailerPivot) this.trailerPivot.visible = hasTrl;

      for (let i = 0; i < Math.min(this.truckWheelObjs.length, tw.length); i++) {
        this.truckWheelObjs[i].targetLift = Number(tw[i][5] || 0);
        this.truckWheelObjs[i].targetSteer = Number(tw[i][4] || 0) * Math.PI * 2;
      }
      for (let i = 0; i < Math.min(this.trlWheelObjs.length, trw.length); i++) {
        this.trlWheelObjs[i].targetLift = Number(trw[i][5] || 0);
        this.trlWheelObjs[i].targetSteer = Number(trw[i][4] || 0) * Math.PI * 2;
      }

      this.wear.eng = +(d.wearEngine || 0);
      this.wear.trn = +(d.wearTrans || 0);
      this.wear.cab = +(d.wearCabin || 0);
      this.wear.chs = +(d.wearChassis || 0);
      this.wear.whl = +(d.wearWheels || 0);
      this.wear.tbd = hasTrl ? +(d.trlDmgBody || 0) : 0;
      this.wear.tch = hasTrl ? +(d.trlDmgChassis || 0) : 0;
      this.wear.twh = hasTrl ? +(d.trlDmgWheels || 0) : 0;
      this.wear.crg = hasTrl ? +(d.cargoDamage || 0) : 0;
      this.trlAngleRad = hasTrl ? Math.max(-0.85, Math.min(0.85, ((d.trlAngle || 0) * Math.PI) / 180)) : 0;

      this._applyWearColors(performance.now() / 1000);
      return BRAND_PRESETS[presetKey];
    }

    _applyWearColors(nowSec) {
      const pulse = 0.5 + 0.5 * Math.sin(nowSec * 5.2);
      const apply = (key, baseEm, edgeKey) => {
        const mat = this.mats[key]; if (!mat) return;
        const pct = this.wear[key] || 0;
        const hex = thermalColorHex(pct);
        mat.color.setHex(hex); mat.emissive.setHex(hex);
        if (pct >= 30) mat.emissiveIntensity = baseEm + 0.35 + pulse * 0.55;
        else if (pct >= 10) mat.emissiveIntensity = baseEm + 0.22 + pulse * 0.20;
        else if (pct >= 4) mat.emissiveIntensity = baseEm + 0.12;
        else mat.emissiveIntensity = baseEm;
        if (edgeKey && this.edgeMats[edgeKey]) this.edgeMats[edgeKey].color.setHex(pct >= 6 ? hex : 0x38bdf8);
      };
      apply("eng", 0.62); apply("trn", 0.54); apply("chs", 0.18);
      apply("whl", 0.72, "whl"); apply("tch", 0.18); apply("twh", 0.68, "twh"); apply("crg", 0.42);
      if (this.edgeMats.crg) this.edgeMats.crg.color.setHex(this.wear.crg >= 6 ? thermalColorHex(this.wear.crg) : 0x34d399);

      // Update Fresnel X-ray holographic shells subtly toward thermal wear!
      const cabHex = this.wear.cab >= 6 ? thermalColorHex(this.wear.cab) : 0x22d3ee;
      this.mats.cabShell.uniforms.uColor.value.setHex(cabHex);
      this.edgeMats.cab.color.setHex(cabHex);
      const trlHex = Math.max(this.wear.tbd, this.wear.tch) >= 6 ? thermalColorHex(Math.max(this.wear.tbd, this.wear.tch)) : 0x22d3ee;
      this.mats.trlShell.uniforms.uColor.value.setHex(trlHex);
      this.edgeMats.tbd.color.setHex(trlHex);
    }

    _emitCallouts() {
      if (!this.onCallouts || !this.viewW || !this.viewH) return;
      const proj = (vec) => {
        this._projVec.copy(vec).project(this.camera);
        return { x: (this._projVec.x * 0.5 + 0.5) * this.viewW, y: (-this._projVec.y * 0.5 + 0.5) * this.viewH, vis: this._projVec.z < 1.0 };
      };
      const trlMax = Math.max(this.wear.tbd, this.wear.tch, this.wear.twh);
      const anyLifted = this.truckWheelObjs.some((w) => w.targetLift > 0.15) || (this.trailerAttached && this.trlWheelObjs.some((w) => w.targetLift > 0.15));
      this.onCallouts({
        eng: { ...proj(this.anchors.eng), pct: this.wear.eng, color: thermalColorCss(this.wear.eng) },
        whl: { ...proj(this.anchors.whl), pct: this.wear.whl, color: thermalColorCss(this.wear.whl) },
        trl: { ...proj(this.anchors.trl), pct: trlMax, color: thermalColorCss(trlMax), show: this.trailerAttached },
        lifted: anyLifted,
      });
    }

    setActive(on) {
      if (this.active === on) return;
      this.active = !!on;
      if (this.active && this.ready) {
        this.resize();
        this.lastFrame = performance.now();
        const loop = (ts) => {
          if (!this.active) { this.rafId = null; return; }
          this.rafId = requestAnimationFrame(loop);
          const dt = Math.min(0.08, Math.max(0.005, (ts - this.lastFrame) / 1000));
          this.lastFrame = ts;

          if (this.autoRotate && !this.dragging && (ts - this.lastInteract > 2400)) this.goalYaw += dt * 0.22;
          const k = Math.min(1, dt * 8.5);
          this.yaw += (this.goalYaw - this.yaw) * k;
          this.pitch += (this.goalPitch - this.pitch) * k;
          this.dist += (this.goalDist - this.dist) * k;

          const goalZ = this.trailerAttached ? -2.35 : 0.85;
          this.target.z += (goalZ - this.target.z) * k;
          if (this.floorGroup) this.floorGroup.position.z = this.target.z;

          const cp = Math.cos(this.pitch);
          this.camera.position.set(
            this.target.x + this.dist * cp * Math.sin(this.yaw),
            this.target.y + this.dist * Math.sin(this.pitch),
            this.target.z + this.dist * cp * Math.cos(this.yaw)
          );
          this.camera.lookAt(this.target);

          if (this.scanGroup && this.scanEnabled) {
            const phase = 0.5 + 0.5 * Math.sin((ts / 1000) * 1.15);
            this.scanGroup.position.z = this._zScanMin + (this._zScanMax - this._zScanMin) * phase;
          }

          const lk = Math.min(1, dt * 6.5);
          const animWheels = (list) => {
            for (let i = 0; i < list.length; i++) {
              const wo = list[i];
              wo.curLift += (wo.targetLift - wo.curLift) * lk;
              wo.curSteer += (wo.targetSteer - wo.curSteer) * lk;
              wo.grp.position.y = wo.baseY + wo.curLift * wo.liftOff;
              wo.grp.rotation.y = wo.curSteer;
              if (wo.liftedRing) wo.liftedRing.visible = wo.curLift > 0.12;
            }
          };
          animWheels(this.truckWheelObjs);
          if (this.trailerPivot) {
            this.trailerPivot.rotation.y = this.trlAngleRad;
            animWheels(this.trlWheelObjs);
          }

          this._applyWearColors(ts / 1000);
          this.renderer.render(this.scene, this.camera);

          this._calloutTimer += dt;
          if (this._calloutTimer >= 0.06) { this._calloutTimer = 0; this._emitCallouts(); }
        };
        this.rafId = requestAnimationFrame(loop);
      } else if (!this.active && this.rafId) {
        cancelAnimationFrame(this.rafId); this.rafId = null;
      }
    }
  }

  window.TruckDmg3D = TruckDmg3D;
  window.detectTruckPreset = detectBrandPreset;
  window.thermalColorCss = thermalColorCss;
})();
