// Runs widget/recovery-widget.js under Node with stand-ins for Scriptable's globals and
// prints what it drew as JSON. Input (argv[2]): {now, family, token, reply, cache, answer}.
import fs from "node:fs";
const input = JSON.parse(process.argv[3]);
const source = fs.readFileSync(process.argv[2], "utf8");
const log = { requests: [], shown: null, keychain: {}, cache: input.cache ?? null, done: false };
if (input.token) log.keychain["garmin-widget-token"] = input.token;

class Box {
  constructor(type) { this.type = type; this.items = []; }
  addText(text) {
    if (typeof text !== "string") throw new TypeError(`addText needs a string, got ${text}`);
    const t = { type: "text", text, centerAlignText() {} };
    this.items.push(t); return t;
  }
  addStack() { const s = new Box("stack"); this.items.push(s); return s; }
  addSpacer(n) { this.items.push({ type: "spacer", n: n ?? null }); }
  setPadding(...p) { this.padding = p; }
  layoutVertically() { this.vertical = true; }
  centerAlignContent() { this.centered = true; }
  async presentMedium() { log.shown = this; }
}
const RealDate = Date;
class FakeDate extends RealDate {
  constructor(...a) { super(...(a.length ? a : [input.now])); }
}
const font = (weight) => (size) => ({ weight, size });
const globals = {
  Date: FakeDate,
  config: { runsInWidget: input.family !== null, widgetFamily: input.family },
  Keychain: {
    contains: (k) => k in log.keychain, get: (k) => log.keychain[k],
    set: (k, v) => { log.keychain[k] = v; },
  },
  FileManager: { local: () => ({
    documentsDirectory: () => "/docs", joinPath: (a, b) => `${a}/${b}`,
    fileExists: () => log.cache !== null, readString: () => log.cache,
    writeString: (_, t) => { log.cache = t; },
  }) },
  Request: class {
    constructor(url) { this.url = url; }
    async loadString() {
      log.requests.push({ url: this.url, headers: this.headers });
      if (!input.reply) throw new Error("offline");
      this.response = { statusCode: input.reply.status };
      return input.reply.body;
    }
  },
  Alert: class {
    addSecureTextField() {} addAction() {} addCancelAction() {}
    async presentAlert() { return input.answer ? 0 : -1; }
    textFieldValue() { return input.answer; }
  },
  ListWidget: class extends Box { constructor() { super("widget"); } },
  Script: { setWidget: (w) => { log.shown = w; }, complete: () => { log.done = true; } },
  Color: class { constructor(hex) { this.hex = hex; } },
  Size: class { constructor(w, h) { this.w = w; this.h = h; } },
  Point: class { constructor(x, y) { this.x = x; this.y = y; } },
  Path: class { constructor() { this.points = []; } move(p) { this.points.push(p); } addLine(p) { this.points.push(p); } },
  DrawContext: class {
    constructor() { this.arcs = []; }
    setLineWidth(w) { this.width = w; } addPath(p) { this.path = p; }
    setStrokeColor(c) { this.stroke = c.hex; }
    strokePath() { this.arcs.push({ color: this.stroke, width: this.width, points: this.path.points }); }
    getImage() { return { arcs: this.arcs, size: this.size.w }; }
  },
  Font: {
    boldSystemFont: font(700), semiboldSystemFont: font(600),
    mediumSystemFont: font(500), systemFont: font(400),
  },
};
const AsyncFunction = (async () => {}).constructor;
await new AsyncFunction(...Object.keys(globals), source)(...Object.values(globals));
process.stdout.write(JSON.stringify(log));
