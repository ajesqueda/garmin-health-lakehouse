// Recovery widget for iPhone, written for the free Scriptable app.
// Home screen: small and medium. Lock screen: circular, rectangular and inline.
//
// Run it once inside Scriptable to save a READ-ONLY GitHub token in the iPhone's
// Keychain. The token is never written in this file.

const REPO = "ajesqueda/garmin-widget-data"; // the private repo holding latest.json
const TOKEN_KEY = "garmin-widget-token";
const BANDS = { green: "#16EC06", yellow: "#FFDE00", red: "#FF0026" };
const TONES = { good: "#16EC06", bad: "#FF5A5A", flat: "#8A97A3" };
const BG = "#101518", TRACK = "#2A333A", TEXT = "#FFFFFF", MUTED = "#8A97A3";
const READY_HOUR = 7, READY_MINUTE = 10; // the morning job is done by about 7:05

// --- What to show --------------------------------------------------------------

// Whole days between the card's date (YYYY-MM-DD, local) and now.
function daysOld(date, now) {
  const [y, m, d] = date.split("-").map(Number);
  const today = Date.UTC(now.getFullYear(), now.getMonth(), now.getDate());
  return Math.round((today - Date.UTC(y, m - 1, d)) / 86400000);
}

function isReadyTime(now) {
  return now.getHours() * 60 + now.getMinutes() >= READY_HOUR * 60 + READY_MINUTE;
}

// Old data must never look like today's: it loses its color and says its date.
function view(data, now) {
  const [y, m, d] = data.date.split("-").map(Number);
  const months = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(" ");
  const fresh = daysOld(data.date, now) <= 0;
  const scored = data.status === "scored" && data.score !== null;
  const captions = { calibrating: "Calibrating", not_enough_data: "Not enough data" };
  return {
    fresh,
    score: scored ? data.score : null,
    big: scored ? `${data.score}%` : "--",
    caption: scored ? "Recovery" : captions[data.status] || "No score",
    when: fresh ? "Today" : `From ${months[m - 1]} ${d}`,
    color: fresh && scored ? BANDS[data.band] || MUTED : MUTED,
    drivers: data.drivers.map((x) => ({ ...x, tone: fresh ? x.tone : "flat" })),
    note: fresh ? data.note || data.workout : "No new data yet. This is an older day.",
  };
}

// When to ask iOS for the next update. It's a request: iOS decides the real time.
function nextRefresh(fresh, now) {
  const next = new Date(now);
  if (!fresh && isReadyTime(now)) {
    next.setMinutes(next.getMinutes() + 30); // today's card is late: keep looking
    return next;
  }
  next.setHours(READY_HOUR, READY_MINUTE, 0, 0);
  if (next <= now) next.setDate(next.getDate() + 1);
  return next;
}

// --- Getting the data ----------------------------------------------------------

function cachePath(fm) {
  return fm.joinPath(fm.documentsDirectory(), "garmin-recovery-latest.json");
}

async function load() {
  const fm = FileManager.local();
  const path = cachePath(fm);
  let problem = "Open Scriptable and run this once";
  if (Keychain.contains(TOKEN_KEY)) {
    try {
      const request = new Request(`https://api.github.com/repos/${REPO}/contents/latest.json`);
      request.headers = {
        Authorization: `Bearer ${Keychain.get(TOKEN_KEY)}`,
        Accept: "application/vnd.github.raw+json",
      };
      request.timeoutInterval = 15;
      const text = await request.loadString();
      const status = request.response.statusCode;
      if (status === 200) {
        const data = JSON.parse(text);
        fm.writeString(path, text);
        return { data };
      }
      problem = status === 401 ? "Token expired: run this in Scriptable"
        : status === 404 ? "No data yet, or the token can't see the repo"
        : `GitHub answered ${status}`;
    } catch (error) {
      problem = "Offline";
    }
  }
  // Offline or refused: the last good card, which view() marks as old if it is.
  if (fm.fileExists(path)) return { data: JSON.parse(fm.readString(path)), problem };
  return { problem };
}

// --- Drawing -------------------------------------------------------------------

function ringImage(share, color, points, lineWidth) {
  const context = new DrawContext();
  context.size = new Size(points, points);
  context.opaque = false;
  context.respectScreenScale = true;
  context.setLineWidth(lineWidth);
  const center = points / 2, radius = (points - lineWidth) / 2;
  const arc = (part, stroke) => {
    const path = new Path();
    const steps = Math.max(2, Math.round(120 * part));
    for (let i = 0; i <= steps; i++) {
      const angle = -Math.PI / 2 + (2 * Math.PI * part * i) / steps;
      const point = new Point(center + radius * Math.cos(angle), center + radius * Math.sin(angle));
      if (i === 0) path.move(point);
      else path.addLine(point);
    }
    context.addPath(path);
    context.setStrokeColor(new Color(stroke));
    context.strokePath();
  };
  arc(1, TRACK);
  if (share > 0) arc(share, color);
  return context.getImage();
}

function addText(parent, text, font, color, lines) {
  const item = parent.addText(text);
  item.font = font;
  item.textColor = new Color(color);
  item.lineLimit = lines || 1;
  item.minimumScaleFactor = 0.6;
  return item;
}

function addRing(parent, v, points) {
  const ring = parent.addStack();
  ring.size = new Size(points, points);
  ring.backgroundImage = ringImage((v.score || 0) / 100, v.color, points, points * 0.09);
  ring.layoutVertically();
  ring.addSpacer();
  const row = ring.addStack();
  row.size = new Size(points, 0);
  row.addSpacer();
  addText(row, v.big, Font.boldSystemFont(points * 0.27), v.fresh ? TEXT : MUTED);
  row.addSpacer();
  ring.addSpacer();
}

function addDrivers(parent, v, size) {
  for (const driver of v.drivers) {
    const row = parent.addStack();
    row.centerAlignContent();
    addText(row, driver.label, Font.mediumSystemFont(size), MUTED);
    row.addSpacer();
    addText(row, driver.value, Font.boldSystemFont(size), v.fresh ? TEXT : MUTED);
    row.addSpacer(4);
    addText(row, driver.arrow, Font.systemFont(size - 2), TONES[driver.tone] || MUTED);
    parent.addSpacer(3);
  }
}

function drawSmall(widget, v) {
  widget.setPadding(12, 12, 10, 12);
  const row = widget.addStack();
  row.addSpacer();
  addRing(row, v, 92);
  row.addSpacer();
  widget.addSpacer(6);
  for (const [text, font, color] of [
    [v.caption, Font.semiboldSystemFont(12), TEXT],
    [v.when, Font.systemFont(11), MUTED],
  ]) {
    const line = widget.addStack();
    line.addSpacer();
    addText(line, text, font, color);
    line.addSpacer();
  }
}

function drawMedium(widget, v) {
  widget.setPadding(12, 14, 10, 14);
  const top = widget.addStack();
  top.centerAlignContent();
  addRing(top, v, 84);
  top.addSpacer(16);
  const side = top.addStack();
  side.layoutVertically();
  const head = side.addStack();
  addText(head, v.caption, Font.semiboldSystemFont(12), TEXT);
  head.addSpacer();
  addText(head, v.when, Font.systemFont(11), MUTED);
  side.addSpacer(5);
  addDrivers(side, v, 12);
  widget.addSpacer(6);
  addText(widget, v.note, Font.systemFont(11), v.fresh ? TEXT : MUTED, 3);
}

function drawLockScreen(widget, v, family) {
  if (family === "accessoryInline") {
    addText(widget, v.fresh ? `${v.caption} ${v.big}` : `${v.when}: ${v.big}`,
      Font.systemFont(12), TEXT);
    return;
  }
  widget.addAccessoryWidgetBackground = family === "accessoryCircular";
  if (family === "accessoryCircular") {
    addText(widget, v.big, Font.boldSystemFont(18), TEXT).centerAlignText();
    addText(widget, v.fresh ? "today" : "old", Font.systemFont(9), TEXT).centerAlignText();
    return;
  }
  addText(widget, `${v.caption} ${v.big}`, Font.boldSystemFont(14), TEXT);
  addText(widget, v.drivers.slice(0, 2).map((x) => `${x.label} ${x.value}`).join("  "),
    Font.systemFont(12), TEXT);
  addText(widget, v.when, Font.systemFont(11), TEXT);
}

function build(result, family, now) {
  const widget = new ListWidget();
  widget.backgroundColor = new Color(BG);
  if (!result.data) {
    addText(widget, "Recovery", Font.semiboldSystemFont(13), TEXT);
    widget.addSpacer(4);
    addText(widget, result.problem, Font.systemFont(12), MUTED, 4);
    widget.refreshAfterDate = nextRefresh(false, now);
    return widget;
  }
  const v = view(result.data, now);
  if (!v.fresh && result.problem) v.note = result.problem;
  if ((family || "").startsWith("accessory")) drawLockScreen(widget, v, family);
  else if (family === "small") drawSmall(widget, v);
  else drawMedium(widget, v);
  widget.refreshAfterDate = nextRefresh(v.fresh, now);
  return widget;
}

// --- Running -------------------------------------------------------------------

async function askForToken() {
  const alert = new Alert();
  alert.title = "Recovery widget";
  alert.message = `Paste a read-only GitHub token for ${REPO}. It stays in this iPhone's Keychain.`;
  alert.addSecureTextField("github_pat_...", "");
  alert.addAction("Save");
  alert.addCancelAction("Cancel");
  if ((await alert.presentAlert()) !== 0) return;
  const token = alert.textFieldValue(0).trim();
  if (token) Keychain.set(TOKEN_KEY, token);
}

async function main() {
  if (!config.runsInWidget && !Keychain.contains(TOKEN_KEY)) await askForToken();
  let result = await load();
  if (!config.runsInWidget && (result.problem || "").startsWith("Token expired")) {
    await askForToken();
    result = await load();
  }
  const widget = build(result, config.widgetFamily, new Date());
  if (config.runsInWidget) Script.setWidget(widget);
  else await widget.presentMedium();
}

await main();
Script.complete();
