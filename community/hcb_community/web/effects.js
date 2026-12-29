// The app's effects (static/fx), without the ones that never end. A robot at work, a market waiting for its portfolio and
// an idea not opened yet each keep a few sparks going for as long as that lasts, and every spark means that the browser
// draws a canvas as large as the window, sixty times a second. A robot works for hours, so on a member's own computer
// that kept most of a processor core and the graphics busy all day.
//
// Here those stay out, and everything that answers an event stays: a press, a robot that starts or ends, new data, a
// new portfolio, a new idea. The sounds are not touched. A robot at work still shows by its mark in the sidebar. Who
// sets the amount of effects to Max gets all of them.

const ENDLESS_CUES = new Set(["think"]);               // several a second for as long as a robot thinks

const all = d => !!d.set && d.set.intensity === "max";

/** `d` does what `fn` says and draws nothing meanwhile: every drawing of the app's asks vis() first. */
function unseen(d, fn) {
  d.vis = () => false;
  try { return fn(); } finally { delete d.vis; }
}

function wrap(proto, name, make) {
  const own = proto[name];
  if (typeof own !== "function") throw new Error(`${name} is not there`);
  return () => { proto[name] = make(own); };
}

export async function start() {
  if (!document.querySelector('script[src*="static/fx/fx.js"]')) return;      // the effects are off for good
  try {
    const [{ Director }, { Ideas }] = await Promise.all([import("../../static/fx/director.js"), import("../../static/fx/ideas.js")]);
    const quiet = own => function (...a) { return all(this) ? own.apply(this, a) : unseen(this, () => own.apply(this, a)); };
    const changes = [
      wrap(Director.prototype, "_auras", quiet),
      wrap(Director.prototype, "_music", quiet),
      wrap(Director.prototype, "_cue", own => function (c, ...a) {
        return all(this) || !ENDLESS_CUES.has(c.cue) ? own.call(this, c, ...a) : unseen(this, () => own.call(this, c, ...a));
      }),
      wrap(Ideas.prototype, "_shimmer", own => function (...a) { return all(this.d) ? own.apply(this, a) : undefined; }),
    ];
    changes.forEach(f => f());                         // all of them or, when the app's effects changed, none
  } catch (e) { console.warn("community effects", e); }
}
