
const LOOPS = 2;

const C = { bg: "#0B1019", panel: "#151c29", panel2: "#1b2433", panel3: "#222c3d", line: "#2A3345", line2: "#344057",
  ink: "#EEF0F4", ink2: "#B9BFCC", ink3: "#828b9c", gold: "#E9AF45", gold2: "#F3C96E", amber: "#c98f2c", brown: "#8a5f1a",
  green: "#6FCB82", red: "#EE765F", blue: "#8FB6EA", blue2: "#5f82b3", violet: "#B79CF0", cyan: "#77D2D8" };

export const STEPS = [
  { title: "Pick an opportunity", drawn: 9, speed: 2 },
  { title: "Choose the instrument", drawn: 9, speed: 2 },
  { title: "Collect the data", drawn: 8, speed: 1.5 },
  { title: "Assemble and replay the history", drawn: 9.5, speed: 1.5 },
  { title: "P34: pre-trained by HyperC, calibrated to your data", drawn: 13.5, speed: 1.5 },
  { title: "Buy on the venue", drawn: 8.5, speed: 1.5 },
  { title: "Deliver or re-sell", drawn: 10, speed: 1.5 },
];

const f2 = n => (Math.round(n * 100) / 100).toString();
let K = 1;
function st(o) {
  return `style="${Object.entries(o).map(([k, v]) => `--${k}:${["t", "dur", "at"].includes(k) && /^-?[\d.]+$/.test(String(v)) ? f2(v / K) + "s" : v}`).join(";")}"`;
}

function bot() {
  return `<ellipse cx="0" cy="1" rx="30" ry="5" fill="#000" opacity=".28"/>
<g class="a-bob">
<line x1="0" y1="-85" x2="0" y2="-75" stroke="${C.ink3}" stroke-width="3" stroke-linecap="round"/>
<circle class="hiw-ant" cx="0" cy="-88" r="5.5" fill="${C.gold}"/>
<path d="M-22 -24q-13 3-15 15M22 -24q13 3 15 15" stroke="${C.ink2}" stroke-width="4" fill="none" stroke-linecap="round"/>
<rect x="-23" y="-31" width="46" height="26" rx="9" fill="${C.panel2}" stroke="${C.gold}" stroke-width="3"/>
<circle cx="0" cy="-18" r="4.5" fill="${C.gold}"/>
<rect x="-30" y="-77" width="60" height="44" rx="14" fill="${C.panel3}" stroke="${C.gold}" stroke-width="3"/>
<rect x="-21" y="-69" width="42" height="26" rx="9" fill="${C.bg}"/>
<g class="hiw-eyes"><circle cx="-9" cy="-57" r="4.2" fill="${C.cyan}"/><circle cx="9" cy="-57" r="4.2" fill="${C.cyan}"/></g>
<path d="M-6 -49q6 4 12 0" stroke="${C.cyan}" stroke-width="2.4" fill="none" stroke-linecap="round"/>
<rect x="-18" y="-6" width="13" height="7" rx="3.5" fill="${C.line2}"/><rect x="5" y="-6" width="13" height="7" rx="3.5" fill="${C.line2}"/>
</g>`;
}

function venue() {
  const W = 166, n = 8, sw = W / n;
  let stripes = "", scallops = "";
  for (let i = 0; i < n; i++) {
    const x = -8 + i * sw, col = i % 2 ? C.gold : C.amber;
    stripes += `<rect x="${f2(x)}" y="10" width="${f2(sw + .3)}" height="22" fill="${col}"/>`;
    scallops += `<circle cx="${f2(x + sw / 2)}" cy="32" r="${f2(sw / 2)}" fill="${col}"/>`;
  }
  return `<rect x="0" y="30" width="150" height="120" rx="6" fill="${C.panel2}" stroke="${C.line2}" stroke-width="2.5"/>
<rect x="12" y="54" width="80" height="60" rx="5" fill="${C.bg}" stroke="${C.line2}" stroke-width="2"/>
<line x1="16" y1="96" x2="88" y2="96" stroke="${C.line2}" stroke-width="2"/>
<rect x="22" y="76" width="16" height="20" rx="2" fill="${C.blue}"/><rect x="44" y="72" width="16" height="24" rx="2" fill="${C.violet}"/><rect x="66" y="80" width="16" height="16" rx="2" fill="${C.green}"/>
<rect x="102" y="72" width="36" height="78" rx="5" fill="${C.panel3}" stroke="${C.line2}" stroke-width="2"/><circle cx="130" cy="113" r="2.6" fill="${C.gold}"/>
${stripes}${scallops}
<rect x="37" y="-14" width="76" height="22" rx="6" fill="${C.bg}" stroke="${C.gold}" stroke-width="2"/>
<text x="75" y="1.5" text-anchor="middle" class="tsign">VENUE</text>`;
}

const box = (s = 26) => `<rect width="${s}" height="${s}" rx="3" fill="${C.amber}" stroke="${C.brown}" stroke-width="2"/><rect x="${f2(s / 2 - 3)}" y="0" width="6" height="${f2(s * .42)}" fill="${C.gold2}" opacity=".85"/>`;
const coin = (r = 9) => `<circle r="${r}" fill="${C.gold}" stroke="${C.gold2}" stroke-width="2"/><text y="4" text-anchor="middle" class="tcoin">$</text>`;
const tick = (x, y, col = C.bg, w = 2.4) => `<path d="M${f2(x - 4.5)} ${f2(y)}l3 3.2l5.5-6.2" stroke="${col}" stroke-width="${w}" fill="none" stroke-linecap="round" stroke-linejoin="round"/>`;
const stamp = (cx, cy, ok) => ok
  ? `<circle cx="${cx}" cy="${cy}" r="9" fill="${C.green}"/>${tick(cx, cy)}`
  : `<circle cx="${cx}" cy="${cy}" r="9" fill="${C.red}"/><path d="M${cx - 3.5} ${cy - 3.5}l7 7m0-7l-7 7" stroke="${C.bg}" stroke-width="2.4" stroke-linecap="round"/>`;
const pointer = () => `<path d="M0 0v24l6.5-5.5 4.6 10 4.4-2-4.6-9.8h8.6z" fill="${C.ink}" stroke="${C.bg}" stroke-width="2" stroke-linejoin="round"/>`;

function gear(cx, cy, ro, ri, n) {
  const step = Math.PI * 2 / n, pt = (r, a) => `${f2(cx + r * Math.cos(a))} ${f2(cy + r * Math.sin(a))}`;
  let d = "";
  for (let i = 0; i < n; i++) {
    const a = i * step;
    d += `${i ? "L" : "M"}${pt(ri, a - step * .28)}L${pt(ro, a - step * .16)}L${pt(ro, a + step * .16)}L${pt(ri, a + step * .28)}`;
  }
  return d + "Z";
}

function skyline(x0, x1, k) {
  let s = "";
  for (let x = x0; x < x1;) {
    k = (k * 37 + 11) % 97;
    const w = 18 + k % 22, h = 26 + (k * 3) % 64;
    s += `<rect x="${x}" y="${298 - h}" width="${w}" height="${h}" fill="#141c2b"/>`;
    for (let wy = 306 - h; wy < 290; wy += 12)
      for (let wx = x + 4; wx < x + w - 5; wx += 8) if ((wx * 7 + wy * 3 + k) % 5 === 0) s += `<rect x="${wx}" y="${wy}" width="3" height="4" fill="${C.gold}" opacity=".2"/>`;
    x += w + 4;
  }
  return s;
}
function backdrop() {
  const stars = [[40, 30], [130, 62], [250, 22], [356, 66], [470, 28], [530, 92], [88, 112], [300, 118], [-60, 70], [620, 50],
    [-150, 30], [-250, 96], [-380, 44], [-520, 110], [-640, 36], [700, 110], [790, 34], [880, 86], [1000, 50], [1120, 104]];
  return `<rect x="-1200" y="-200" width="2960" height="740" fill="#0f1521"/>
${stars.map(([x, y]) => `<circle cx="${x}" cy="${y}" r="1.5" fill="${C.line2}"/>`).join("")}
<circle cx="760" cy="74" r="17" fill="#1b2433"/><circle cx="768" cy="68" r="15" fill="#0f1521"/>
${skyline(-1180, -14, 5)}${skyline(576, 1740, 17)}
<rect x="-1200" y="298" width="2960" height="300" fill="#121927"/>
<line x1="-1200" y1="298" x2="1760" y2="298" stroke="${C.line}" stroke-width="2"/>`;
}

const ICON = {
  bag: c => `<rect x="-6" y="-3" width="12" height="10" rx="2" fill="${c}"/><path d="M-3.2 -3v-1.6a3.2 3.2 0 0 1 6.4 0v1.6" stroke="${c}" stroke-width="1.8" fill="none"/>`,
  phone: c => `<rect x="-4.5" y="-7" width="9" height="14" rx="2" fill="none" stroke="${c}" stroke-width="1.8"/><circle cy="4" r="1.1" fill="${c}"/>`,
  shoe: c => `<path d="M-7 5v-8.5q3 2 5.5 0l2.5 3.5q5 .5 6 3v2z" fill="${c}"/>`,
  ticket: c => `<path d="M-7 -4.5h14v3a1.5 1.5 0 0 0 0 3v3h-14v-3a1.5 1.5 0 0 0 0-3z" fill="${c}"/>`,
  chart: c => `<path d="M-7 5l4.5-5 3 2.5 6.5-7.5" stroke="${c}" stroke-width="2.2" fill="none" stroke-linecap="round" stroke-linejoin="round"/><circle cx="7" cy="-5" r="1.8" fill="${c}"/>`,
  crypto: c => `<circle r="7.5" fill="${c}"/><text y="3.6" text-anchor="middle" class="tico">B</text>`,
  cards: c => `<rect x="-7.5" y="-5" width="9" height="12" rx="1.5" fill="${c}" opacity=".5" transform="rotate(-14)"/><rect x="-2" y="-6.5" width="9" height="12" rx="1.5" fill="${c}"/>`,
  watch: c => `<rect x="-2.8" y="-8.5" width="5.6" height="17" rx="2" fill="${c}" opacity=".45"/><circle r="5.2" fill="${C.bg}" stroke="${c}" stroke-width="2"/><path d="M0 -2.6v2.6h2.4" stroke="${c}" stroke-width="1.3" fill="none" stroke-linecap="round"/>`,
};
const opp = (label, icon, x, y, w, col, hi) => `<rect x="${x}" y="${y}" width="${w}" height="24" rx="12" fill="${hi ? "rgba(233,175,69,.18)" : C.panel}" stroke="${hi ? C.gold : C.line2}" stroke-width="${hi ? 2.5 : 1.5}"/>
<g transform="translate(${x + 14},${y + 12})">${ICON[icon](col)}</g><text x="${x + 27}" y="${y + 16}" class="tc"${hi ? ` style="fill:${C.gold2}"` : ""}>${label}</text>`;

function sceneIdea() {
  const OPPS = [
    ["Retail", "bag", 18, 76, 76, 140, 118, C.gold],
    ["Electronics", "phone", 4, 124, 104, 124, 156, C.blue],
    ["Sneakers", "shoe", 8, 172, 94, 136, 196, C.red],
    ["Tickets", "ticket", 16, 220, 82, 160, 224, C.violet],
    ["Stocks & FX", "chart", 258, 76, 104, 214, 116, C.green],
    ["Crypto", "crypto", 258, 124, 82, 234, 150, C.gold2],
    ["Trading cards", "cards", 258, 172, 112, 220, 192, C.cyan],
    ["Watches", "watch", 258, 220, 92, 196, 224, C.ink2]];
  const SEL = 6, PICK = 4;
  let opps = "";
  OPPS.forEach(([label, icon, x, y, w, px, py, col], k) => {
    const t = f2(.6 + k * .26), ex = x < 178 ? x + w : x;
    const one = `<line x1="${ex}" y1="${y + 12}" x2="${px}" y2="${py}" stroke="${col}" stroke-width="1.5" stroke-opacity=".5" class="a-fade" ${st({ t })}/>
<circle cx="${px}" cy="${py}" r="4" fill="none" stroke="${col}" stroke-width="1.5" class="a-ring" ${st({ t: f2(+t + .4) })}/>
<g class="a-pop" ${st({ t })}><circle cx="${px}" cy="${py}" r="4" fill="${col}" stroke="${C.bg}" stroke-width="1.5"/></g>
<g class="a-pop" ${st({ t })}>${opp(label, icon, x, y, w, col)}</g>`;
    opps += k === SEL ? one : `<g class="a-dim" ${st({ t: PICK + .2 })}>${one}</g>`;
  });
  const land = `<path d="M116 112q14-15 34-11q11 6 5 18q-11 4-13 15q-8 7-16-2q-11-6-10-20z"/><path d="M150 170q10-2 14 8q2 14-8 30q-6 6-8-4q-6-18 2-34z"/><path d="M196 110q12-6 22 0q2 8-6 10q10 4 8 20q-4 20-14 30q-8 2-8-10q-6-14 0-26q-8-4-2-24z"/><path d="M230 196q8-2 10 6q-4 6-10 2z"/>`;
  const chip = (x, w, label, t) => `<g class="a-pop" ${st({ t })}><rect x="${x}" y="150" width="${w}" height="22" rx="11" fill="${C.panel3}" stroke="${C.line2}" stroke-width="1.5"/><text x="${x + w / 2}" y="165" text-anchor="middle" class="tc">${label}</text></g>`;
  return `<g class="hiw-sc s1">
<text x="178" y="30" text-anchor="middle" class="tk a-fade" ${st({ t: .2 })}>OPPORTUNITIES ALL OVER THE WORLD</text>
<text x="178" y="50" text-anchor="middle" class="ts a-fade" ${st({ t: .5 })}>from retail to finance, crypto and collectibles</text>
<g class="a-pop" ${st({ t: .1 })}>
  <path d="M178 88A78 78 0 0 1 178 244" fill="none" stroke="${C.ink3}" stroke-width="4" stroke-linecap="round"/>
  <line x1="178" y1="244" x2="178" y2="284" stroke="${C.ink3}" stroke-width="5" stroke-linecap="round"/>
  <ellipse cx="178" cy="291" rx="34" ry="6.5" fill="${C.panel3}" stroke="${C.line2}" stroke-width="2"/>
  <circle cx="178" cy="166" r="70" fill="#1c3656"/>
  <clipPath id="hiw-globe"><circle cx="178" cy="166" r="70"/></clipPath>
  <g clip-path="url(#hiw-globe)"><g class="hiw-land" fill="#3c7656">${land}<g transform="translate(140,0)">${land}</g></g></g>
  <ellipse cx="178" cy="166" rx="34" ry="70" fill="none" stroke="#fff" stroke-opacity=".1" stroke-width="1.5"/>
  <ellipse cx="178" cy="166" rx="70" ry="22" fill="none" stroke="#fff" stroke-opacity=".1" stroke-width="1.5"/>
  <circle cx="178" cy="166" r="70" fill="none" stroke="${C.blue2}" stroke-width="2.5"/>
  <path d="M128 126a62 62 0 0 1 34-28" fill="none" stroke="#fff" stroke-opacity=".18" stroke-width="5" stroke-linecap="round"/>
</g>
${opps}
<text x="178" y="324" text-anchor="middle" class="tm a-fade" ${st({ t: 2.9 })}>…and many more markets</text>
<circle cx="314" cy="184" r="34" fill="none" stroke="${C.gold2}" stroke-width="3" class="a-burst" ${st({ t: PICK - .05 })}/>
<g class="a-pop" ${st({ t: PICK })}>${opp(...OPPS[SEL].slice(0, 5), C.cyan, true)}</g>
<g class="a-to" ${st({ t: 3, dur: .9, fx: "150px", fy: "90px", fo: 0 })}><g transform="translate(332,188)">${pointer()}</g></g>
<g class="a-pop" ${st({ t: PICK + .4 })}>
  <rect x="378" y="40" width="170" height="144" rx="14" fill="${C.panel2}" stroke="${C.line2}" stroke-width="2"/>
  <text x="392" y="62" class="tk">BUSINESS IDEA</text>
</g>
<g class="a-to" ${st({ t: PICK + .7, dur: .8, fx: "-134px", fy: "102px", fo: 0 })}>${opp("Trading cards", "cards", 392, 70, 112, C.cyan, true)}</g>
<text x="392" y="118" class="ts a-in" ${st({ t: PICK + 1.3 })}>Buy below the usual price,</text>
<text x="392" y="136" class="ts g a-in" ${st({ t: PICK + 1.7 })}>resell within 7 days.</text>
${chip(392, 44, "daily", PICK + 2.1)}${chip(442, 52, "7 days", PICK + 2.3)}${chip(500, 40, "$500", PICK + 2.5)}
<g transform="translate(463,298)">${bot()}</g>
</g>`;
}

function sceneInstrument() {
  const FACTS = [["Price gap vs usual", "18%"], ["Sells within", "~4 days"], ["Holding cost", "low"], ["Buyers pay", "fixed prices"]];
  const facts = FACTS.map(([a, b], i) => `<g class="a-in" ${st({ t: f2(.3 + i * .3) })}><text x="30" y="${90 + i * 26}" class="tm">${a}</text><text x="178" y="${90 + i * 26}" text-anchor="end" class="tc"${i ? "" : ` style="fill:${C.gold2}"`}>${b}</text></g>`).join("");
  const ROUTES = [["Consignment", 292, 236], ["Timed sale", 320, 182], ["Markdown", 348, 214], ["Auction", 424, 154],
    ["Dealer quote", 456, 200], ["Short sale", 494, 82]];
  let dots = "";
  ROUTES.forEach(([n, x, y], i) => {
    dots += `<g class="a-dim" ${st({ t: i === 5 ? 5.3 : 4.3 })}><g class="a-pop" ${st({ t: f2(1.7 + i * .2) })}><circle cx="${x}" cy="${y}" r="5.5" fill="${C.blue}" stroke="${C.bg}" stroke-width="1.5"/><text x="${x + 9}" y="${y + 4}" class="tdot">${n}</text></g></g>`;
  });
  const leg = (x, w, a, b, t) => `<g class="a-pop" ${st({ t })}><rect x="${x}" y="264" width="${w}" height="24" rx="12" fill="${C.panel}" stroke="${C.gold}" stroke-width="1.5"/><text x="${x + w / 2}" y="280" text-anchor="middle" class="tc"><tspan style="fill:${C.gold2}">${a}</tspan> · ${b}</text></g>`;
  const arrow = (x, t) => `<path d="M${x} 270l7 6-7 6" stroke="${C.gold}" stroke-width="2" fill="none" stroke-linecap="round" stroke-linejoin="round" class="a-fade" ${st({ t })}/>`;
  return `<g class="hiw-sc s2">
<g class="a-pop" ${st({ t: .1 })}>
  <rect x="16" y="44" width="174" height="140" rx="12" fill="${C.panel2}" stroke="${C.line2}" stroke-width="2"/>
  <text x="30" y="66" class="tk">MARKET ECONOMICS</text>
</g>
${facts}
<path d="M194 114C216 114 220 150 240 150" stroke="${C.gold}" stroke-width="2" stroke-dasharray="3 5" fill="none" class="a-fade" ${st({ t: 1.4 })}/>
<g class="a-fade" ${st({ t: .1 })}>
  <text x="395" y="30" text-anchor="middle" class="tk">EVERY ROUTE: PROFIT vs RISK</text>
  <path d="M250 52V250H542" stroke="${C.line2}" stroke-width="2" fill="none"/>
  <path d="M246 58l4-7 4 7zM536 246l7 4-7 4z" fill="${C.line2}"/>
  <text x="258" y="60" class="tm">profit</text><text x="540" y="242" text-anchor="end" class="tm">risk</text>
</g>
${dots}
<g class="a-pop" ${st({ t: 2.9 })}><circle cx="372" cy="108" r="5.5" fill="${C.blue}" stroke="${C.bg}" stroke-width="1.5"/></g>
<text x="381" y="112" class="tdot a-win" ${st({ t: 2.9, dur: 2.4 })}>Fixed-ask resale</text>
<path d="M262 246C280 200 344 136.5 372 108C400 79.5 470 72 508 70" stroke="${C.violet}" stroke-width="3" fill="none" stroke-linecap="round" class="a-draw" ${st({ t: 3.2, dur: 1, len: "360px" })}/>
<text x="514" y="74" class="tdot a-fade" style="fill:${C.violet};--t:${f2(3.9 / K)}s">frontier</text>
<g class="a-pop" ${st({ t: 4.5 })}><circle cx="250" cy="232" r="4.5" fill="${C.ink2}"/><text x="242" y="236" text-anchor="end" class="tdot">cash</text></g>
<path d="M250 232L430 49" stroke="${C.gold}" stroke-width="2.5" fill="none" stroke-linecap="round" class="a-draw" ${st({ t: 4.6, dur: .7, len: "260px" })}/>
<text x="436" y="50" class="tdot a-fade" style="fill:${C.gold2};--t:${f2(5 / K)}s">most profit per unit of risk</text>
<circle cx="372" cy="108" r="22" fill="none" stroke="${C.gold2}" stroke-width="3" class="a-burst" ${st({ t: 5.25 })}/>
<circle cx="372" cy="108" r="7" fill="none" stroke="${C.gold}" stroke-width="2" class="a-ring" ${st({ t: 5.6 })}/>
<g class="a-pop" ${st({ t: 5.3 })}><circle cx="372" cy="108" r="7.5" fill="${C.gold}" stroke="${C.bg}" stroke-width="2"/></g>
<g class="a-pop" ${st({ t: 5.5 })}><rect x="250" y="76" width="112" height="24" rx="12" fill="rgba(233,175,69,.18)" stroke="${C.gold}" stroke-width="2"/><text x="306" y="92" text-anchor="middle" class="tc" style="fill:${C.gold2}">Fixed-ask resale</text></g>
<g class="a-pop" ${st({ t: 5.8 })}><rect x="386" y="112" width="104" height="24" rx="12" fill="rgba(111,203,130,.16)" stroke="${C.green}" stroke-width="2"/>${tick(404, 124, C.green, 2.6)}<text x="416" y="128.5" class="tok">Supported</text></g>
${leg(230, 74, "buy", "spot", 6)}${arrow(309, 6.2)}${leg(324, 90, "hold", "7 days", 6.3)}${arrow(419, 6.5)}${leg(434, 104, "list", "fixed ask", 6.6)}
<text x="280" y="324" text-anchor="middle" class="tm a-fade" ${st({ t: 7 })}>one route of 30,932 — the robot proposes it, you commit it</text>
<g transform="translate(100,298)">${bot()}</g>
</g>`;
}

function sceneData() {
  const disc = (y, t) => `<g class="a-pop" ${st({ t })}>
  <ellipse cx="95" cy="${y + 28}" rx="52" ry="12" fill="#2b3b57" stroke="${C.blue}" stroke-width="2.5"/>
  <rect x="43" y="${y}" width="104" height="28" fill="#2b3b57"/>
  <line x1="43" y1="${y}" x2="43" y2="${y + 28}" stroke="${C.blue}" stroke-width="2.5"/><line x1="147" y1="${y}" x2="147" y2="${y + 28}" stroke="${C.blue}" stroke-width="2.5"/>
  <ellipse cx="95" cy="${y}" rx="52" ry="12" fill="#3b5378" stroke="${C.blue}" stroke-width="2.5"/>
  <circle cx="64" cy="${y + 17}" r="3" fill="${C.cyan}"/></g>`;
  const tok = (kind, t) => {
    const [fill, txt, tc] = { l: [C.gold, "$", "#1d1503"], s: [C.green, "✓", "#0d2414"], f: [C.red, "%", "#2a0f08"] }[kind];
    return `<g class="a-stream" ${st({ t })}><g transform="translate(400,198)"><rect x="-15" y="-10" width="30" height="20" rx="5" fill="${fill}"/><text y="4.5" text-anchor="middle" style="font-size:12px;font-weight:800;fill:${tc}">${txt}</text></g></g>`;
  };
  return `<g class="hiw-sc s2">
<path d="M400 200Q260 40 120 196" stroke="${C.line2}" stroke-width="2" stroke-dasharray="4 7" fill="none"/>
<g class="a-fade" ${st({ t: .1 })}><g transform="translate(392,148)">${venue()}</g></g>
${disc(258, .2)}${disc(228, 2.6)}${disc(198, 4.8)}
<text x="95" y="176" text-anchor="middle" class="tcnt a-win" ${st({ t: 0, dur: 2.6 })}>1,204 rows</text>
<text x="95" y="176" text-anchor="middle" class="tcnt a-win" ${st({ t: 2.6, dur: 2.2 })}>18,930 rows</text>
<text x="95" y="176" text-anchor="middle" class="tcnt a-fade" ${st({ t: 4.8 })}>52,610 rows</text>
${tok("l", .4)}${tok("s", 1)}${tok("f", 1.6)}${tok("l", 2.2)}
<g transform="translate(262,298)">${bot()}</g>
<circle cx="262" cy="174" r="15" fill="${C.panel}" stroke="${C.blue}" stroke-width="2.5"/>
<line x1="262" y1="174" x2="268" y2="177" stroke="${C.ink2}" stroke-width="2.5" stroke-linecap="round"/>
<line x1="262" y1="174" x2="262" y2="163" stroke="${C.gold}" stroke-width="2.5" stroke-linecap="round" class="hiw-hand a-spin" ${st({ dur: "2s" })}/>
<text x="284" y="178" class="tm">every 15 min</text>
<g class="a-pop" ${st({ t: 6.6 })}><rect x="36" y="128" width="118" height="26" rx="13" fill="rgba(111,203,130,.16)" stroke="${C.green}" stroke-width="2"/>${tick(52, 141, C.green, 2.6)}<text x="64" y="145" class="tok">ready for P34</text></g>
</g>`;
}

function sceneHistory() {
  const dates = ["Nov 19", "Nov 20", "Nov 21", "Nov 22", "Nov 23"];
  const outs = [[1, 1, 0], [1, 0, 1], [0, 1, 1], [1, 1, 0], [1, 0, 1]];
  const page = (x, label, ghost) => `<g transform="translate(${x},56)"${ghost ? ' opacity=".3"' : ""}>
  <rect width="78" height="118" rx="8" fill="${C.panel2}" stroke="${C.line2}" stroke-width="2"/>
  <path d="M0 8a8 8 0 0 1 8-8h62a8 8 0 0 1 8 8v14h-78z" fill="${C.gold}"/>
  <text x="39" y="16" text-anchor="middle" class="tdate">${label}</text>
  ${[40, 66, 92].map(y => `<rect x="10" y="${y - 4}" width="36" height="8" rx="4" fill="${C.line2}"/>`).join("")}</g>`;
  let pages = page(14, "Nov 18", true), stamps = "";
  dates.forEach((d, i) => {
    const x = 104 + i * 90;
    pages += page(x, d);
    outs[i].forEach((ok, k) => { stamps += `<g class="a-pop" ${st({ t: 1.8 + i + .25 + k * .2 })}>${stamp(x + 62, 56 + [40, 66, 92][k], ok)}</g>`; });
  });
  return `<g class="hiw-sc s3">
<g class="a-to" ${st({ t: .1, dur: 1.4, fx: "-260px", fo: 1 })}>${pages}</g>
${stamps}
<g class="a-scan" ${st({ t: 1.8, dur: 5 })}><rect x="99" y="51" width="88" height="128" rx="11" fill="none" stroke="${C.cyan}" stroke-width="3"/></g>
<g class="a-pulse"><path d="M48 18l-20 12 20 12zM72 18l-20 12 20 12z" fill="${C.gold}"/></g>
<text x="82" y="35" class="ts">replaying the past, day by day</text>
<g transform="translate(60,298)">${bot()}</g>
<text x="318" y="214" text-anchor="middle" class="ts a-in" ${st({ t: 7 })}>every past deal, labelled with what really happened</text>
<text x="294" y="262" text-anchor="end" class="tm a-fade" ${st({ t: 7.3 })}>P34 learns from these</text>
<path d="M304 258H440" stroke="${C.violet}" stroke-width="3" stroke-linecap="round" fill="none" class="a-draw" ${st({ t: 7.4, dur: .5, len: "140px" })}/>
<path d="M446 258l-10-6v12z" fill="${C.violet}" class="a-pop" ${st({ t: 7.8 })}/>
<g class="a-pop" ${st({ t: 7.9 })}><circle cx="476" cy="258" r="26" fill="${C.panel2}" stroke="${C.violet}" stroke-width="3"/><text x="476" y="263" text-anchor="middle" class="tp34s">P34</text></g>
</g>`;
}

function sceneP34() {
  const SMALL = .38, sx = f2(508 - SMALL * 420), sy = f2(298 - SMALL * 298), smallCy = 298 - SMALL * (298 - 186);
  let racks = "";
  for (const x of [312, 480]) {
    racks += `<rect x="${x}" y="112" width="48" height="174" rx="5" fill="${C.bg}" stroke="${C.line2}" stroke-width="2"/>`;
    for (let r = 0; r < 6; r++) {
      const y = 120 + r * 27;
      racks += `<rect x="${x + 6}" y="${y}" width="36" height="20" rx="3" fill="${C.panel3}"/><rect x="${x + 28}" y="${y + 8}" width="10" height="4" rx="2" fill="${C.line2}"/>
<circle cx="${x + 14}" cy="${y + 10}" r="2.4" fill="${C.green}" class="a-twinkle" style="--t:${(r * 7 + x) % 10 / 10}s"/><circle cx="${x + 22}" cy="${y + 10}" r="2.4" fill="${C.cyan}" class="a-twinkle" style="--t:${(r * 3 + x) % 7 / 10}s"/>`;
    }
  }
  const factory = `<rect x="300" y="98" width="240" height="200" rx="8" fill="${C.panel2}" stroke="${C.line2}" stroke-width="2.5"/>
${racks}
<circle cx="420" cy="190" r="46" fill="${C.violet}" opacity=".16" class="a-pulse"/>
<circle cx="420" cy="190" r="36" fill="${C.bg}" stroke="${C.violet}" stroke-width="3"/>
<rect x="380" y="250" width="80" height="6" rx="3" fill="${C.bg}"/>
<rect x="380" y="250" width="80" height="6" rx="3" fill="${C.violet}" class="a-growx" style="transform-origin:0 50%;--t:${f2(1.4 / K)}s;--dur:${f2(3.4 / K)}s"/>
<text x="420" y="274" text-anchor="middle" class="tdot">pre-training</text>
<rect x="340" y="74" width="160" height="26" rx="7" fill="${C.bg}" stroke="${C.gold}" stroke-width="2"/>
<text x="420" y="92" text-anchor="middle" class="tsign">HYPERC TRAINING</text>`;

  const SIT = [["2008 crash", "M0 4l14 2 10-2 6 4 28 18", C.red], ["Bubble", "M0 22c14 0 20-22 30-22s16 22 28 22", C.gold],
    ["Black swan", "M0 8h38l5 16 3-12h12", C.ink], ["Herd bias", null, C.violet], ["Flash crash", "M0 6h24l6 16 6-16h22", C.red],
    ["Slow drift", "M0 20l14-4 14 2 14-8 16-4", C.green], ["Panic", "M0 2h12v6h12v6h12v6h22", C.red],
    ["Holiday rush", "M0 22h30l8-20 6 20h14", C.green], ["Stale prices", "M0 12h58", C.ink3]];
  const ORDER = [4, 0, 7, 2, 5, 8, 1, 6, 3];
  let sits = "";
  SIT.forEach(([label, d, col], k) => {
    const x = 18 + k % 3 * 86, y = 60 + Math.floor(k / 3) * 64, swan = label === "Black swan", i = ORDER.indexOf(k);
    const chart = d ? `<path d="${d}" stroke="${col}" stroke-width="2.2" fill="none" stroke-linecap="round" stroke-linejoin="round"${label === "Stale prices" ? ' stroke-dasharray="3 4"' : ""}/>`
      : [3, 9, 20, 13, 6, 3].map((h, j) => `<rect x="${4 + j * 9}" y="${24 - h}" width="7" height="${h}" rx="1.5" fill="${col}"/>`).join("");
    sits += `<g class="a-leave" ${st({ t: f2(1.5 + i * .3), dur: .7, dx: f2(420 - x - 39) + "px", dy: f2(190 - y - 26) + "px", s: .15 })}><g class="a-pop" ${st({ t: f2(.2 + k * .08) })}>
  <rect x="${x}" y="${y}" width="78" height="52" rx="7" fill="${swan ? "#05070b" : C.panel}" stroke="${swan ? C.ink3 : C.line2}" stroke-width="1.5"/>
  <g transform="translate(${x + 10},${y + 8})">${chart}</g>
  <text x="${x + 8}" y="${y + 45}" class="tdot"${swan ? ` style="fill:${C.ink}"` : ""}>${label}</text></g></g>`;
  });

  const model = `<circle cx="280" cy="150" r="62" fill="${C.panel}" stroke="${C.violet}" stroke-width="4"/>
<g class="a-spin" ${st({ dur: "7s" })}><path d="${gear(280, 150, 46, 38, 12)}" fill="none" stroke="${C.violet}" stroke-width="3" stroke-linejoin="round" opacity=".5"/></g>
<text x="280" y="158" text-anchor="middle" class="tp34">P34</text>
<text x="280" y="176" text-anchor="middle" class="tdot">pre-trained</text>`;

  const chip = (y0, col, t) => `<g class="a-fly" ${st({ t, dur: .9, dx: "100px", dy: f2(150 - y0) + "px", s: .4 })}><rect x="166" y="${y0 - 8}" width="22" height="16" rx="3" fill="${col}"/></g>`;
  const gauge = (gx, label, fin, from, t) => `<g class="a-pop" ${st({ t })}>
  <path d="M${gx - 24} 262A24 24 0 0 1 ${gx - 12} 241.2" stroke="${C.green}" stroke-width="6" fill="none"/>
  <path d="M${gx - 12} 241.2A24 24 0 0 1 ${gx + 12} 241.2" stroke="${C.gold}" stroke-width="6" fill="none"/>
  <path d="M${gx + 12} 241.2A24 24 0 0 1 ${gx + 24} 262" stroke="${C.red}" stroke-width="6" fill="none"/>
  <line x1="${gx}" y1="262" x2="${gx}" y2="243" stroke="${C.ink}" stroke-width="3" stroke-linecap="round" class="hiw-hand a-turn" style="transform:rotate(${fin}deg);--fr:${from}deg;--t:${f2((t + .3) / K)}s;--dur:${f2(1.1 / K)}s"/>
  <circle cx="${gx}" cy="262" r="4" fill="${C.gold}"/>
  <text x="${gx}" y="283" text-anchor="middle" class="tdot">${label}</text></g>`;
  const row = (y, label, t) => `<g class="a-to" ${st({ t, dur: .7, fx: f2(280 - 472) + "px", fy: f2(150 - y - 11) + "px", fs: .3 })}><rect x="406" y="${y}" width="132" height="22" rx="6" fill="${C.gold}" stroke="${C.gold2}" stroke-width="1.5"/>${tick(420, y + 11, "#1d1503", 2.4)}<text x="432" y="${y + 15}" class="tgc">${label}</text></g>`;
  const ledger = [[192, 1], [208, 0], [224, 1]].map(([y, ok]) => `<rect x="28" y="${y - 2.5}" width="92" height="5" rx="2.5" fill="${C.line2}"/><circle cx="146" cy="${y}" r="5.5" fill="${ok ? C.green : C.red}"/>`).join("");

  return `<g class="hiw-sc s4">
<g class="a-dim" ${st({ t: 6, o: .65 })}><g class="a-to" ${st({ t: 5, dur: 1.2, fx: f2(420 - 508) + "px", fy: f2(186 - smallCy) + "px", fs: f2(1 / SMALL), fo: 1 })}><g transform="translate(${sx},${sy}) scale(${SMALL})">${factory}</g></g></g>
<text x="508" y="316" text-anchor="middle" class="tdot a-fade" ${st({ t: 6 })}>HyperC datacenter</text>
<text x="146" y="44" text-anchor="middle" class="tk a-win" ${st({ t: .1, dur: 4.7 })}>MARKET SITUATIONS</text>
<g class="a-win" ${st({ t: 3.4, dur: 1.8 })}><rect x="345" y="38" width="150" height="24" rx="12" fill="rgba(183,156,240,.16)" stroke="${C.violet}" stroke-width="1.5"/><text x="420" y="54" text-anchor="middle" class="tc" style="fill:${C.violet}">1,000,000+ learned</text></g>
<text x="280" y="324" text-anchor="middle" class="tm a-win" ${st({ t: 1, dur: 4 })}>crashes, black swans, biases — millions of them</text>
${sits}
<g class="a-fade" ${st({ t: 6 })}><g opacity=".12"><circle cx="280" cy="150" r="78" fill="${C.violet}" class="a-pulse"/></g></g>
<g class="a-pop" ${st({ t: 6.2 })}>
  <rect x="16" y="60" width="150" height="86" rx="10" fill="${C.panel2}" stroke="${C.line2}" stroke-width="2"/>
  <text x="28" y="80" class="tk">YOUR MARKET DATA</text>
  <path d="M28 124l10-8 8 6 10-14M76 110l8 4 10-12M114 96l10 14 12-6 8 6" stroke="${C.blue}" stroke-width="2.2" fill="none" stroke-linecap="round" stroke-linejoin="round"/>
  <circle cx="66" cy="114" r="6" fill="${C.red}"/><text x="66" y="117.5" text-anchor="middle" class="tico">!</text>
  <circle cx="104" cy="102" r="6" fill="${C.red}"/><text x="104" y="105.5" text-anchor="middle" class="tico">!</text>
  <text x="28" y="139" class="tdot" style="fill:${C.red}">gaps · stale · biased</text>
</g>
<g class="a-pop" ${st({ t: 6.5 })}>
  <rect x="16" y="160" width="150" height="86" rx="10" fill="${C.panel2}" stroke="${C.line2}" stroke-width="2"/>
  <text x="28" y="180" class="tk">YOUR TRADES</text>
  ${ledger}
  <text x="28" y="240" class="tdot">wins and losses</text>
</g>
<path d="M168 103C190 103 196 128 214 136M168 203C190 203 196 172 214 164" stroke="${C.line2}" stroke-width="2" stroke-dasharray="3 5" fill="none" class="a-fade" ${st({ t: 6.7 })}/>
${chip(103, C.red, 6.9)}${chip(203, C.green, 7.15)}${chip(103, C.blue, 7.4)}${chip(203, C.red, 7.65)}
<g class="a-to" ${st({ t: 5, dur: 1.2, fx: "140px", fy: "40px", fs: .5, fo: 1 })}>${model}</g>
${gauge(236, "bias", -25, 75, 7.9)}${gauge(324, "risk", 15, -75, 8.1)}
<g class="a-pop" ${st({ t: 9.3 })}><rect x="356" y="250" width="96" height="24" rx="12" fill="rgba(111,203,130,.16)" stroke="${C.green}" stroke-width="2"/>${tick(372, 262, C.green, 2.4)}<text x="383" y="266.5" class="tok">calibrated</text></g>
<path d="M280 80a70 70 0 1 1 0 140a70 70 0 1 1 0-140" fill="none" stroke="${C.gold}" stroke-width="4" stroke-linecap="round" class="a-draw" ${st({ t: 9.5, dur: 1.2, len: "440px" })}/>
<g class="a-fade" ${st({ t: 10.3 })}><path d="M360 150H386" stroke="${C.gold}" stroke-width="2.5" stroke-linecap="round"/><path d="M393 150l-8-5v10z" fill="${C.gold}"/></g>
<g class="a-pop" ${st({ t: 10.4 })}>
  <rect x="396" y="56" width="152" height="146" rx="12" fill="${C.panel2}" stroke="${C.gold}" stroke-width="2"/>
  <text x="408" y="76" class="tk">TRADE PORTFOLIO</text>
</g>
${row(88, "Booster box ×2", 10.7)}${row(116, "Graded card ×1", 11)}${row(144, "Sealed set ×4", 11.3)}
<text x="408" y="189" class="tok a-in" ${st({ t: 11.8 })}>expected +$184</text>
<text x="280" y="324" text-anchor="middle" class="tm a-fade" ${st({ t: 12.1 })}>pre-trained at HyperC, calibrated to your data</text>
</g>`;
}

function sceneBuy() {
  const doc = (k, title, t) => {
    const x = 18 + k * 8, y = 40 + k * 24;
    return `<g class="a-pop" ${st({ t })}>
  <rect x="${x}" y="${y}" width="130" height="120" rx="6" fill="#ece4cf" stroke="#b8ab8c" stroke-width="1.5"/>
  <text x="${x + 10}" y="${y + 16}" class="tdoc">${title}</text>
  ${[34, 46, 58, 70].map((d, i) => `<rect x="${x + 10}" y="${y + d}" width="${[96, 84, 92, 60][i]}" height="4" rx="2" fill="#c9bea3"/>`).join("")}
  <line x1="${x + 10}" y1="${y + 104}" x2="${x + 120}" y2="${y + 104}" stroke="#9a8f75" stroke-width="1.2"/>
</g>
<path d="M${x + 14} ${y + 98}c6-14 10 6 16-4s8-10 10 2 8 4 12-6 10 4 16 0" stroke="#24426e" stroke-width="2" fill="none" stroke-linecap="round" stroke-linejoin="round" class="a-draw" ${st({ t: f2(t + .3), dur: .7, len: "110px" })}/>
<g class="a-win" ${st({ t: f2(t + .3), dur: .9 })}><g class="a-to" ${st({ t: f2(t + .3), dur: .7, fx: "-56px", fy: "4px", fo: 1 })}><g transform="translate(${x + 70},${y + 94})"><path d="M0 0l3-9 16-16 6 6-16 16z" fill="${C.gold}" stroke="${C.brown}" stroke-width="1.2" stroke-linejoin="round"/></g></g></g>
<g class="a-pop" ${st({ t: f2(t + 1.1) })}>${stamp(x + 117, y + 12, true)}</g>`;
  };
  const docs = doc(0, "VENUE TERMS", .3) + doc(1, "PURCHASE ORDER", 1.4) + doc(2, "PAYMENT", 2.9);
  const goldIn = [[274, 246], [294, 242], [314, 246]].map(([x, y]) => `<g class="a-leave" ${st({ t: 3.6, dur: .7, dx: "151px", dy: "-17px", s: .4 })}><rect x="${x}" y="${y}" width="18" height="14" rx="3" fill="${C.gold}" stroke="${C.gold2}" stroke-width="1.5"/></g>`).join("");
  const boxesIn = [[272, 238, 4.8], [296, 236, 5.1], [318, 240, 5.4]].map(([x, y, t]) => `<g class="a-to" ${st({ t, dur: .6, fx: f2(512 - x - 11) + "px", fy: "10px", fs: .6 })}><g transform="translate(${x},${y})">${box(22)}</g></g>`).join("");
  const coins = [3.2, 3.45, 3.7].map(t => `<g class="a-arc" ${st({ t, dur: .9, dx: "205px", dy: "159px", h: "50px" })}><g transform="translate(239,63)">${coin()}</g></g>`).join("");
  return `<g class="hiw-sc s5">
${docs}
<g transform="translate(392,148)">${venue()}</g>
<g class="a-to" ${st({ t: .2, dur: 2.2, fx: "-190px", fo: 1 })}>
  <g transform="translate(238,298)">${bot()}</g>
  ${goldIn}${boxesIn}
  <path d="M266 258h70l-8 28h-54z" fill="${C.panel3}" stroke="${C.ink3}" stroke-width="3" stroke-linejoin="round"/>
  <line x1="266" y1="258" x2="258" y2="246" stroke="${C.ink3}" stroke-width="3" stroke-linecap="round"/>
  <circle cx="280" cy="292" r="5" fill="${C.bg}" stroke="${C.ink3}" stroke-width="2.5"/><circle cx="322" cy="292" r="5" fill="${C.bg}" stroke="${C.ink3}" stroke-width="2.5"/>
</g>
<g class="a-until" ${st({ t: 2.9 })}><g class="a-press" ${st({ t: 2.6 })}><rect x="184" y="46" width="110" height="34" rx="10" fill="${C.gold}"/><text x="239" y="68" text-anchor="middle" class="tbtn">Place it</text></g></g>
<g class="a-pop" ${st({ t: 2.9 })}><rect x="184" y="46" width="110" height="34" rx="10" fill="${C.green}"/><text x="239" y="68" text-anchor="middle" class="tbtn w">Placed ✓</text></g>
<circle cx="239" cy="63" r="34" fill="none" stroke="${C.gold2}" stroke-width="3" class="a-burst" ${st({ t: 2.65 })}/>
<text x="239" y="34" text-anchor="middle" class="tm a-fade" ${st({ t: 1.8 })}>you — or autopilot, within your limit</text>
${coins}
<g class="a-to" ${st({ t: 1.6, dur: .9, fx: "150px", fy: "-60px", fo: 0 })}><g transform="translate(262,70)">${pointer()}</g></g>
</g>`;
}

function sceneSell() {
  return `<g class="hiw-sc s6">
<g transform="translate(392,148)">${venue()}</g>
<g class="a-drive" ${st({ t: 3.2, dur: 1.6 })}><g transform="translate(22,298)">
  <rect x="0" y="-40" width="34" height="30" rx="7" fill="${C.blue2}"/><rect x="5" y="-34" width="16" height="12" rx="3" fill="${C.bg}"/>
  <rect x="30" y="-22" width="76" height="12" rx="3" fill="${C.blue}"/>
  <g class="a-pop" ${st({ t: 2.9 })}><g transform="translate(56,-48)">${box(26)}</g></g>
  <circle cx="18" cy="-8" r="9" fill="${C.bg}" stroke="${C.ink3}" stroke-width="3"/><circle cx="86" cy="-8" r="9" fill="${C.bg}" stroke="${C.ink3}" stroke-width="3"/>
</g></g>
<text x="14" y="236" class="tdeliv a-fade" ${st({ t: 3.4 })}>← delivered</text>
<line x1="150" y1="196" x2="150" y2="298" stroke="${C.line2}" stroke-width="4" stroke-linecap="round"/>
<line x1="262" y1="196" x2="262" y2="298" stroke="${C.line2}" stroke-width="4" stroke-linecap="round"/>
<line x1="146" y1="240" x2="266" y2="240" stroke="${C.line2}" stroke-width="4" stroke-linecap="round"/>
<line x1="146" y1="198" x2="266" y2="198" stroke="${C.line2}" stroke-width="3" stroke-linecap="round"/>
<g class="a-leave" ${st({ t: 2.3, dur: .6, dx: "-82px", dy: "36px" })}><g transform="translate(160,214)">${box(26)}</g></g>
<g class="a-leave" ${st({ t: 5.3, dur: .9, dx: "220px", dy: "14px", s: .8 })}>
  <g transform="translate(210,214)">${box(26)}</g>
  <g class="a-pop" ${st({ t: 4.6 })}><path d="M232 206h22l6 7-6 7h-22z" fill="${C.gold2}" stroke="${C.brown}" stroke-width="1.2"/><text x="244" y="216.5" text-anchor="middle" class="ttag">$159</text></g>
</g>
<g transform="translate(196,272)">${box(26)}</g>
<circle cx="206" cy="170" r="14" fill="${C.panel}" stroke="${C.gold}" stroke-width="2.5"/>
<line x1="206" y1="170" x2="206" y2="160" stroke="${C.ink2}" stroke-width="2.5" stroke-linecap="round" class="hiw-hand a-spin3" ${st({ t: .3 })}/>
<text x="206" y="146" text-anchor="middle" class="ts">held until it matures</text>
<g class="a-pop" ${st({ t: 6.2 })}><g transform="translate(424,226)">${box(20)}</g><path d="M442 222h16l5 5-5 5h-16z" fill="${C.gold2}"/></g>
<g transform="translate(320,298)">${bot()}</g>
<g class="a-arc" ${st({ t: 6.8, dur: .8, dx: "-120px", dy: "-15px", h: "50px" })}><g transform="translate(440,222)">${coin()}</g></g>
<text x="320" y="182" text-anchor="middle" class="tpnl a-in" ${st({ t: 7.6 })}>+$37</text>
<path d="M468 126C430 50 270 46 216 120" fill="none" stroke="${C.gold}" stroke-width="3" stroke-linecap="round" class="a-draw" ${st({ t: 8.2, dur: 1, len: "340px" })}/>
<path d="M213.6 123.2L225.6 117.1L215.9 110z" fill="${C.gold}" class="a-pop" ${st({ t: 9.1 })}/>
<text x="342" y="52" text-anchor="middle" class="tloop a-fade" ${st({ t: 8.7 })}>next menu ↺</text>
</g>`;
}

function view() {
  const bars = STEPS.map((s, i) => `<li><button type="button" class="hiw-step" data-i="${i}" aria-label="Step ${i + 1}: ${s.title}"><span class="hiw-pbar"><i></i></span></button></li>`).join("");
  return `<div class="hiw-art" aria-hidden="true"><svg viewBox="0 0 560 340" xmlns="http://www.w3.org/2000/svg" focusable="false">${backdrop()}<g class="hiw-scene"></g></svg></div>
<button type="button" class="hiw-play" aria-pressed="false" aria-label="Pause"><span class="hiw-pi" aria-hidden="true">❚❚</span></button>
<ol class="hiw-rail">${bars}</ol>`;
}

let SCENES = null;
const scenes = () => SCENES || (SCENES = [sceneIdea, sceneInstrument, sceneData, sceneHistory, sceneP34, sceneBuy, sceneSell]
  .map((draw, i) => { K = STEPS[i].speed; const svg = draw(); K = 1; return svg; }));

export function explainer() {
  const root = document.createElement("section");
  root.className = "hiw";
  root.setAttribute("aria-label", "What happens when you build a business");
  root.innerHTML = view();
  const $ = s => root.querySelector(s), $$ = s => [...root.querySelectorAll(s)];
  const steps = $$(".hiw-step"), play = $(".hiw-play"), scene = $(".hiw-scene"), S_ = scenes();
  let cur = 0, rounds = 0, ended = false;

  function setPaused(on) {
    root.classList.toggle("hiw-paused", on);
    play.setAttribute("aria-pressed", String(on));
    play.querySelector(".hiw-pi").textContent = on ? "▶" : "❚❚";
    play.setAttribute("aria-label", on ? (ended ? "Play again" : "Play") : "Pause");
  }

  function show(i) {
    cur = i; ended = false;
    for (const b of steps) b.classList.remove("on", "done");
    void root.offsetWidth;
    root.style.setProperty("--d", f2(STEPS[i].drawn / STEPS[i].speed) + "s");
    scene.innerHTML = S_[i];
    steps.forEach((b, k) => {
      if (k < i) b.classList.add("done"); else if (k === i) b.classList.add("on");
      if (k === i) b.setAttribute("aria-current", "step"); else b.removeAttribute("aria-current");
    });
  }

  function next() {
    if (cur < STEPS.length - 1) return show(cur + 1);
    if (++rounds < LOOPS) return show(0);
    ended = true;
    setPaused(true);
  }

  root.addEventListener("animationend", e => {
    if (e.animationName === "hiw-fill" && e.target.closest(".hiw-step.on")) next();
  });
  steps.forEach((b, k) => b.addEventListener("click", () => { rounds = 0; show(k); setPaused(false); }));
  play.addEventListener("click", () => {
    if (ended) { rounds = 0; show(0); setPaused(false); return; }
    setPaused(!root.classList.contains("hiw-paused"));
  });
  if (typeof IntersectionObserver === "function") {
    const io = new IntersectionObserver(entries => {
      if (!root.isConnected) { io.disconnect(); return; }
      root.classList.toggle("hiw-off", !entries[entries.length - 1].isIntersecting);
    }, { threshold: .2 });
    io.observe(root);
  }
  show(0);
  return root;
}
