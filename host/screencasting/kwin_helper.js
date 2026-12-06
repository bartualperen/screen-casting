// Screen Casting helper for KWin. The host loads it at runtime (do not install it).
//  - reports the PIDs of windows on the device's virtual monitor (for audio routing)
//  - registers a global shortcut that sends the active window to the device and back
const SERVICE = "dev.screencasting.Host";
const OBJECT = "/dev/screencasting/Host";
const IFACE = "dev.screencasting.Host";
const PREFIX = "Virtual-virtual-xdp-kde";  // outputs created by the ScreenCast portal

function deviceOutput() {
    for (const o of workspace.screens) {
        if (o.name.startsWith(PREFIX)) return o;
    }
    return null;
}

let lastReport = null;
function report() {
    const out = deviceOutput();
    const pids = [];
    if (out) {
        for (const w of workspace.windowList()) {
            if (w.normalWindow && !w.minimized && w.output === out && w.pid > 0) pids.push(w.pid);
        }
    }
    const s = pids.join(",");
    if (s !== lastReport) {
        lastReport = s;
        callDBus(SERVICE, OBJECT, IFACE, "WindowsOnDevice", s);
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

const home = new Map();  // window id -> where it came from
let lastNormal = null;   // the tray menu steals activation, so remember the last real window
workspace.windowActivated.connect(w => { if (w && w.normalWindow) lastNormal = w; });

function toggle() {
    let w = workspace.activeWindow;
    if (!w || !w.normalWindow) w = lastNormal;
    const out = deviceOutput();
    if (!w || !w.normalWindow || !out) return;
    const id = w.internalId.toString();
    if (w.output === out) {
        const h = home.get(id);
        let target = null;
        for (const o of workspace.screens) {
            if (h && o.name === h.output) target = o;
        }
        if (!target) target = workspace.screens.find(o => o !== out) || null;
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
    } else {
        const g = w.frameGeometry;
        home.set(id, { output: w.output.name, x: g.x, y: g.y, width: g.width, height: g.height,
                       fullScreen: w.fullScreen });
        w.fullScreen = false;
        workspace.sendClientToScreen(w, out);
        w.fullScreen = true;
        workspace.activeWindow = w;
    }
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
if (workspace.activeWindow && workspace.activeWindow.normalWindow) lastNormal = workspace.activeWindow;
workspace.screensChanged.connect(report);
for (const w of workspace.windowList()) watch(w);

registerShortcut("ScreenCastingToggle", "Screen Casting: send window to device / back",
                 "%SHORTCUT%", toggle);
report();
