// Screen Casting helper for KWin. The host loads it at runtime (do not install it).
//  - reports, per device monitor, the PIDs of the windows on it (for audio routing)
//  - registers a global shortcut that moves the active window PC -> device 1 -> device 2 -> PC
const SERVICE = "dev.screencasting.Host";
const OBJECT = "/dev/screencasting/Host";
const IFACE = "dev.screencasting.Host";
const PREFIX = "Virtual-virtual-xdp-kde";  // outputs created by the ScreenCast portal

function deviceOutputs() {
    const outs = [];
    for (const o of workspace.screens) {
        if (o.name.startsWith(PREFIX)) outs.push(o);
    }
    outs.sort((a, b) => a.geometry.x - b.geometry.x || a.geometry.y - b.geometry.y);
    return outs;
}

let lastReport = null;
function report() {
    const outs = deviceOutputs();
    const data = outs.map(o => ({ x: o.geometry.x, y: o.geometry.y, pids: [] }));
    for (const w of workspace.windowList()) {
        if (!w.normalWindow || w.minimized || w.pid <= 0) continue;
        const i = outs.indexOf(w.output);
        if (i >= 0) data[i].pids.push(w.pid);
    }
    const s = JSON.stringify(data);
    if (s !== lastReport) {
        lastReport = s;
        callDBus(SERVICE, OBJECT, IFACE, "WindowsOnDevices", s);
    }
}

const watched = new Set();
function watch(w) {
    const id = w.internalId.toString();
    if (watched.has(id)) return;
    watched.add(id);
    w.outputChanged.connect(report);
    w.minimizedChanged.connect(report);
}

const home = new Map();  // window id -> where it was on the PC
let lastNormal = null;   // the tray menu steals activation, so remember the last real window
workspace.windowActivated.connect(w => { if (w && w.normalWindow) lastNormal = w; });

function sendHome(w, outs) {
    const id = w.internalId.toString();
    const h = home.get(id);
    let target = null;
    for (const o of workspace.screens) {
        if (h && o.name === h.output && outs.indexOf(o) < 0) target = o;
    }
    if (!target) target = workspace.screens.find(o => outs.indexOf(o) < 0) || null;
    w.fullScreen = false;
    if (target) workspace.sendClientToScreen(w, target);
    if (h) {
        try {
            const g = w.frameGeometry;
            g.x = h.x; g.y = h.y; g.width = h.width; g.height = h.height;
            w.frameGeometry = g;
        } catch (e) { /* keep KWin's placement */ }
        w.fullScreen = h.fullScreen;
        home.delete(id);
    }
}

function sendTo(w, out) {
    const id = w.internalId.toString();
    if (!home.has(id)) {
        const g = w.frameGeometry;
        home.set(id, { output: w.output.name, x: g.x, y: g.y, width: g.width, height: g.height,
                       fullScreen: w.fullScreen });
    }
    w.fullScreen = false;
    workspace.sendClientToScreen(w, out);
    w.fullScreen = true;
}

function cycle() {
    let w = workspace.activeWindow;
    if (!w || !w.normalWindow) w = lastNormal;
    const outs = deviceOutputs();
    if (!w || !w.normalWindow || outs.length === 0) return;
    const i = outs.indexOf(w.output);
    if (i < 0) sendTo(w, outs[0]);
    else if (i + 1 < outs.length) sendTo(w, outs[i + 1]);
    else sendHome(w, outs);
    workspace.activeWindow = w;
    report();
}

workspace.windowAdded.connect(w => { watch(w); report(); });
workspace.windowRemoved.connect(w => {
    const id = w.internalId.toString();
    watched.delete(id);
    home.delete(id);
    if (lastNormal === w) lastNormal = null;
    report();
});
workspace.screensChanged.connect(report);
for (const w of workspace.windowList()) watch(w);
if (workspace.activeWindow && workspace.activeWindow.normalWindow) lastNormal = workspace.activeWindow;

// Cursor position while it is on a device monitor (the host only clicks after this confirms
// that an emulated pointer move really landed there).
let cursorInside = false;
workspace.cursorPosChanged.connect(() => {
    const p = workspace.cursorPos;
    const inside = deviceOutputs().some(o => p.x >= o.geometry.x && p.x < o.geometry.x + o.geometry.width &&
                                             p.y >= o.geometry.y && p.y < o.geometry.y + o.geometry.height);
    if (inside) callDBus(SERVICE, OBJECT, IFACE, "Cursor", JSON.stringify({ x: p.x, y: p.y }));
    else if (cursorInside) callDBus(SERVICE, OBJECT, IFACE, "Cursor", "{}");
    cursorInside = inside;
});

registerShortcut("ScreenCastingToggle", "Screen Casting: move window to the next device / back",
                 "%SHORTCUT%", cycle);
report();
