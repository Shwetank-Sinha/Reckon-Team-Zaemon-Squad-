"use strict";

const $ = id => document.getElementById(id);
const {files, ...graph} = JSON.parse($("repository").textContent);
const colors = ["#48dbcb", "#ad8aff", "#ffaf5c", "#619bff", "#fa789e", "#91d764",
  "#4fc3fa", "#f5d858", "#e18aff", "#fc8767", "#81a1e8", "#6de5a2", "#bca692", "#92a1b8"];
const vertices = new Map(graph.nodes.map(n => [n.id, {
  ...n, color:colors[n.group % colors.length], neighbors:new Set(), links:[],
  radius:3.4 + 1.6 * Math.sqrt(n.degree), x:0, y:0
}]));
const all = Array.from(vertices.values()).sort((a,b) => b.degree - a.degree);
const edges = graph.edges.map(e => {
  const a = vertices.get(e.source), b = vertices.get(e.target);
  const link = {...e, a, b};
  a.neighbors.add(b);
  b.neighbors.add(a);
  a.links.push(link);
  b.links.push(link);
  return link;
});
const communities = graph.groups.map((name,i) => ({name, nodes:all.filter(n => n.group === i)}));
const mobile = matchMedia("(max-width:880px)");
const canvas = $("map");
const ctx = canvas.getContext("2d");
const enabled = new Set();
let width = 1, height = 1, ratio = 1, zoom = 1, panX = 0, panY = 0;
let scope = "all", selected = null, hovered = null, labels = true, isolated = false;
let activePath = null, visible = [], connections = [], frame = 0;
let pointer = null, shownLabels = [];
const clamp = (v,min,max) => Math.min(max,Math.max(min,v));
const otherEnd = (link,node) => link.a === node ? link.b : link.a;
const inScope = n => scope === "all" || (scope === "files") === (n.kind === "File");

// Give dense communities space, then balance link tension and node repulsion.
// Stable initialization keeps the user's bearings between searches and filters.
function layout() {
  const anchors = [];
  const angle = Math.PI * (3 - Math.sqrt(5));
  communities.forEach((group,i) => {
    const distance = Math.sqrt(i) * 137;
    const anchor = {x:distance * Math.cos(i * angle) * 1.42, y:distance * Math.sin(i * angle)};
    anchors.push(anchor);
    group.nodes.forEach((n,j) => {
      const r = Math.sqrt(j) * 19;
      n.x = anchor.x + Math.cos(j * angle + i) * r;
      n.y = anchor.y + Math.sin(j * angle + i) * r;
      n.vx = n.vy = 0;
    });
  });
  for (let step = 0; step < 210; step++) {
    const speed = 1 - step / 210;
    for (let i = 0; i < all.length; i++) {
      const a = all[i], anchor = anchors[a.group];
      a.vx += (anchor.x - a.x) * .026;
      a.vy += (anchor.y - a.y) * .026;
      for (let j = i + 1; j < all.length; j++) {
        const b = all[j];
        const dx = b.x - a.x, dy = b.y - a.y;
        const d2 = dx*dx + dy*dy + .01;
        const gap = a.radius + b.radius + 12;
        let f = (a.group === b.group ? 17 : 12) / d2;
        if (d2 < gap * gap) f += (gap / Math.sqrt(d2) - 1) * .36;
        a.vx -= dx*f;
        a.vy -= dy*f;
        b.vx += dx*f;
        b.vy += dy*f;
      }
    }
    for (const {a,b,kind} of edges) {
      const dx = b.x - a.x, dy = b.y - a.y;
      const f = (a.group === b.group ? .039 : .005) * (kind === "defines" ? .65 : 1)
        * (1 - 44 / Math.max(44, Math.hypot(dx,dy)));
      const wa = f / Math.sqrt(a.degree), wb = f / Math.sqrt(b.degree);
      a.vx += dx*wa;
      a.vy += dy*wa;
      b.vx -= dx*wb;
      b.vy -= dy*wb;
    }
    for (const n of all) {
      n.x += clamp(n.vx,-15,15)*speed;
      n.y += clamp(n.vy,-15,15)*speed;
      n.vx *= .54;
      n.vy *= .54;
    }
  }
}

function resize() {
  width = canvas.clientWidth;
  height = canvas.clientHeight;
  ratio = Math.min(2,window.devicePixelRatio || 1);
  canvas.width = width * ratio;
  canvas.height = height * ratio;
  fit();
}

function fit() {
  const points = activePath?.nodes ?? visible;
  if (!points.length) return draw();
  const xs = points.map(n => n.x), ys = points.map(n => n.y);
  const x1 = Math.min(...xs), x2 = Math.max(...xs);
  const y1 = Math.min(...ys), y2 = Math.max(...ys);
  const innerWidth = width - Math.min(120,width*.18);
  const innerHeight = Math.max(80,height-(activePath ? 220 : 170));
  // Preserve the communities on tall screens by rotating the initial projection.
  projection.turn = height > width * 1.24;
  projection.x = (x1+x2)/2;
  projection.y = (y1+y2)/2;
  const sx = innerWidth / Math.max(100,projection.turn ? y2-y1 : x2-x1);
  const sy = innerHeight / Math.max(100,projection.turn ? x2-x1 : y2-y1);
  const limit = Math.min(sx,sy,3) * (points.length > 10 ? 1.55 : 1);
  projection.sx = Math.min(limit,sx);
  projection.sy = Math.min(limit,sy);
  zoom = 1;
  panX = panY = 0;
  draw();
}

const projection = {x:0,y:0,sx:1,sy:1,turn:false};
function changeZoom(factor,x = width/2,y = height/2) {
  const next = clamp(zoom * factor,.22,12);
  panX = (panX + width/2 - x) * next / zoom + x - width/2;
  panY = (panY + height/2 + 5 - y) * next / zoom + y - height/2 - 5;
  zoom = next;
  hover(null);
  draw();
}

function project(n) {
  const dx = n.x-projection.x, dy = n.y-projection.y;
  n.px = width/2 + panX + (projection.turn ? dy : dx)*projection.sx*zoom;
  n.py = height/2 + 5 + panY + (projection.turn ? -dx : dy)*projection.sy*zoom;
  const scale = Math.sqrt(projection.sx*projection.sy)*zoom;
  n.r = clamp(n.radius * Math.pow(scale,.56),2.1,28);
}

function draw() {
  if (!frame) frame = requestAnimationFrame(paint);
}

function paint() {
  frame = 0;
  ctx.setTransform(ratio,0,0,ratio,0,0);
  ctx.clearRect(0,0,width,height);
  ctx.fillStyle = "#65769335";
  for (let x = panX % 26; x < width; x += 26) {
    for (let y = panY % 26; y < height; y += 26) ctx.fillRect(x,y,1.1,1.1);
  }
  $("scale").textContent = Math.round(zoom*100)+"%";
  const focus = hovered || selected;
  const lit = activePath ? new Set(activePath.nodes) :
    focus ? new Set([focus, ...focus.neighbors]) : null;
  for (const n of visible) project(n);
  const bright = [];
  for (const link of connections) {
    const {a,b} = link;
    if (activePath ? activePath.edges.includes(link) : a === focus || b === focus) {
      bright.push(link);
      continue;
    }
    ctx.globalAlpha = lit ? .065 : a.group === b.group ? .45 : .24;
    ctx.strokeStyle = a.group === b.group ? a.color : "#9fbbeb";
    ctx.lineWidth = .85;
    ctx.beginPath();
    ctx.moveTo(a.px,a.py);
    ctx.lineTo(b.px,b.py);
    ctx.stroke();
  }
  ctx.globalAlpha = 1;
  for (const link of bright) {
    const {a,b} = link;
    const angle = Math.atan2(b.py-a.py,b.px-a.px);
    const x = b.px-(b.r+3)*Math.cos(angle), y = b.py-(b.r+3)*Math.sin(angle);
    ctx.strokeStyle = ctx.fillStyle = activePath ? "#a1fff1" : a.color;
    ctx.setLineDash(link.evidence === "inferred" ? [5,4] : []);
    ctx.lineWidth = activePath ? 2.4 : 1.6;
    ctx.beginPath();
    ctx.moveTo(a.px,a.py);
    ctx.lineTo(x,y);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.beginPath();
    ctx.moveTo(x,y);
    ctx.lineTo(x-7*Math.cos(angle-.47),y-7*Math.sin(angle-.47));
    ctx.lineTo(x-7*Math.cos(angle+.47),y-7*Math.sin(angle+.47));
    ctx.fill();
  }
  const paintOrder = lit ? [...visible].sort((a,b) => Number(lit.has(a)) - Number(lit.has(b))) : visible;
  for (const n of paintOrder) {
    const dim = lit && !lit.has(n);
    const emphasis = activePath?.nodes.includes(n) || n === selected || n === hovered;
    ctx.globalAlpha = dim ? .18 : 1;
    if (!dim && (emphasis || n.degree >= 8)) {
      ctx.shadowColor = n.color;
      ctx.shadowBlur = n.r * 1.6;
    }
    ctx.fillStyle = n.color;
    ctx.beginPath();
    ctx.arc(n.px,n.py,n.r,0,2*Math.PI);
    ctx.fill();
    ctx.shadowBlur = 0;
    ctx.strokeStyle = "#09121c";
    ctx.lineWidth = 1.2;
    ctx.stroke();
    if (emphasis || n.degree >= 12) {
      ctx.beginPath();
      ctx.arc(n.px,n.py,n.r+2.8,0,Math.PI*2);
      ctx.strokeStyle = emphasis ? "#ffffff" : n.color+"99";
      ctx.lineWidth = emphasis ? 1.7 : 1;
      ctx.stroke();
    }
  }
  ctx.globalAlpha = 1;
  shownLabels = [];
  const candidates = activePath?.nodes ?? (focus ? [focus,...visible.filter(n => n !== focus && lit.has(n))] : visible);
  if (labels || focus || activePath) drawLabels(candidates);
}

function drawLabels(nodes) {
  const occupied = (activePath?.nodes ?? visible).map(n => [n.px-n.r-1,n.py-n.r-1,n.px+n.r+1,n.py+n.r+1]);
  const budget = clamp(Math.floor(width*height*zoom / 31000),7,100);
  ctx.textBaseline = "middle";
  ctx.lineJoin = "round";
  for (const n of nodes) {
    if (shownLabels.length >= budget && !activePath) break;
    const important = n.degree >= 12 || activePath || selected === n || hovered === n;
    ctx.font = important ? "600 13px Segoe UI, sans-serif" : "12px Segoe UI, sans-serif";
    const label = n.name;
    const w = ctx.measureText(label).width;
    const pad = n.r+6;
    const offsets = [[-w/2,pad+7],[pad,0],[-pad-w,0],[-w/2,-pad-7]];
    if (important) {
      for (let d = 15; d <= 95; d += 16) {
        offsets.push([pad+d,0],[-pad-w-d,0],[-w/2,pad+d],[-w/2,-pad-d],
          [pad,d],[-pad-w,-d],[pad,-d],[-pad-w,d]);
      }
    }
    for (const [dx,dy] of offsets) {
      const x = n.px+dx, y = n.py+dy;
      if (x<4 || x+w>width-4 || y<15 || y>height-15) continue;
      if ((y<62 && (x<275 || x+w>width-115)) || (y>height-65 && (x<210 || x+w>width-178))) continue;
      const rect = [x-4,y-9,x+w+4,y+9];
      if (occupied.some(b => b[0]<rect[2] && b[2]>rect[0] && b[1]<rect[3] && b[3]>rect[1])) continue;
      const endX = clamp(n.px,x,x+w);
      if (Math.hypot(endX-n.px,dy) > pad+10) {
        ctx.strokeStyle = n.color+"99";
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(n.px,n.py);
        ctx.lineTo(endX,y);
        ctx.stroke();
      }
      ctx.lineWidth = 4;
      ctx.strokeStyle = "#0a0f19";
      ctx.strokeText(label,x,y);
      ctx.fillStyle = important ? "#f2f6ff" : "#c0ccdf";
      ctx.fillText(label,x,y);
      occupied.push(rect);
      shownLabels.push({n,rect});
      break;
    }
  }
}

function element(tag,cls,text) {
  const el = document.createElement(tag);
  el.className = cls;
  if (text != null) el.textContent = text;
  return el;
}

function row(node,subtitle,action = () => inspect(node)) {
  const btn = element("button","row");
  const dot = element("span","swatch");
  dot.style.setProperty("--color",node.color);
  const title = element("span","title mono",node.name);
  if (subtitle) title.append(element("small","",subtitle));
  btn.append(dot,title);
  btn.onclick = action;
  btn.onmouseenter = () => hover(node);
  btn.onmouseleave = () => hover(null);
  return btn;
}

function sidebar(open) {
  $("panel").hidden = !open;
  $("backdrop").hidden = !mobile.matches || !open;
  $("expand").setAttribute("aria-label",open ? "Expand graph" : "Show sidebar");
  $("expand").title = $("expand").getAttribute("aria-label");
}

function panel(name) {
  for (const tab of ["overview","detail","trace"]) $(tab).hidden = tab !== name;
  $("panel").classList.toggle("wide",name !== "overview");
  $("panel").scrollTop = 0;
  sidebar(!mobile.matches || name !== "overview");
}

function refresh() {
  hover(null);
  visible = all.filter(n => inScope(n) && enabled.has(n.group)
    && (!isolated || selected === n || selected?.neighbors.has(n)));
  const nodes = new Set(visible);
  connections = edges.filter(e => nodes.has(e.a) && nodes.has(e.b));
  $("stats").textContent = visible.length + " nodes  ·  " + connections.length + " links";
  $("empty").hidden = visible.length !== 0;
  for (const button of $("views").children) {
    button.setAttribute("aria-pressed",button.dataset.view === scope);
  }
  const list = $("groups");
  list.replaceChildren();
  communities.forEach(({name,nodes},i) => {
    const count = nodes.filter(inScope).length;
    if (!count) return;
    const group = element("div","group" + (enabled.has(i) ? "" : " off"));
    const index = list.children.length;
    const box = element("input","");
    box.type = "checkbox";
    box.setAttribute("aria-label","Show "+name);
    box.checked = enabled.has(i);
    box.style.setProperty("--color",nodes[0].color);
    box.onchange = () => {
      if (box.checked) enabled.add(i);
      else enabled.delete(i);
      refresh();
      if (list.children.length) list.querySelectorAll("input")[index]?.focus({preventScroll:true});
    };
    const isolate = enabled.size === 1 && enabled.has(i);
    const pick = element("button","row",name);
    pick.setAttribute("aria-pressed",isolate);
    pick.title = isolate ? "Restore all communities" : "Isolate "+name;
    pick.append(element("span","count",count));
    pick.onclick = () => {
      enabled.clear();
      if (isolate) communities.forEach((_,j) => enabled.add(j));
      else enabled.add(i);
      if (mobile.matches) sidebar(false);
      refresh();
    };
    group.append(box,pick);
    list.append(group);
  });
  const top = visible.filter(n => n.degree && (scope === "files" || n.kind !== "File")).slice(0,5);
  $("hubs").replaceChildren(...top.map(n => {
    const btn = row(n);
    btn.append(element("span","count",n.degree));
    return btn;
  }));
  $("hubs").parentElement.hidden = !top.length;
  fit();
}

function overview(reset = false) {
  selected = activePath = null;
  isolated = false;
  if (reset) {
    scope = "all";
    communities.forEach((_,i) => enabled.add(i));
  }
  panel("overview");
  refresh();
}

function inspect(n) {
  $("matches").hidden = true;
  $("search").value = "";
  if (!inScope(n)) scope = "all";
  enabled.add(n.group);
  selected = n;
  isolated = false;
  activePath = null;
  panel("detail");
  $("name").textContent = n.name;
  $("name").style.color = n.color;
  $("location").textContent = n.path + (n.kind === "File" ? "" : ":"+n.start);
  $("kind").textContent = n.kind;
  $("doc").textContent = [n.route,n.doc].filter(Boolean).join(" · ");
  $("openSource").disabled = files[n.path] === null;
  $("openSource").textContent = $("openSource").disabled ? "Binary asset" : "View source";
  $("focus").disabled = !n.degree;
  $("focus").textContent = "Isolate neighbors";
  const box = $("connections");
  box.replaceChildren();
  const byType = new Map();
  const inverse = {calls:"Called by",dispatches:"Dispatched by",defines:"Defined in",references:"Referenced by","defaults to":"Default for",
    requests:"Requested by",imports:"Imported by",writes:"Written by",reads:"Read by",creates:"Created by"};
  for (const e of n.links) {
    const title = n === e.a ? e.kind : inverse[e.kind];
    if (!byType.has(title)) byType.set(title,[]);
    byType.get(title).push(e);
  }
  for (const [title,links] of byType) {
    box.append(element("h3","",title+" · "+links.length));
    for (const link of links) {
      const neighbor = otherEnd(link,n);
      const site = link.a.path.split("/").pop()+":"+link.lines.join(", ");
      box.append(row(neighbor,link.evidence+" · "+site));
    }
  }
  box.hidden = !n.links.length;
  refresh();
}

function source(whole) {
  const n = selected;
  const lines = files[n.path].split("\n");
  const start = whole ? 1 : n.start;
  const end = whole ? lines.length : n.end ?? lines.length;
  $("sourcePath").textContent = n.path + (n.kind === "File" ? "" : ":" + n.start);
  $("whole").hidden = n.kind === "File";
  $("whole").textContent = whole ? "Selection only" : "Entire file";
  $("whole").onclick = () => source(!whole);
  const rows = lines.slice(start-1,end).map((line,i) => {
    const el = element("span",n.kind !== "File" && start+i === n.start ? "target" : "");
    el.append(element("b","",start+i),document.createTextNode(line || " "));
    return el;
  });
  $("code").replaceChildren(...rows);
  if (!$("source").open) $("source").showModal();
  const first = rows[Math.max(0,n.start-4)];
  $("code").scrollTo(0,whole && first ? first.offsetTop-$("code").offsetTop : 0);
}

function search() {
  const text = $("search").value.trim().toLowerCase();
  const choices = $("matches");
  choices.hidden = !text;
  if (!text) return;
  const terms = text.split(/\s+/);
  const matches = all.filter(n => {
    const description = [n.name,n.path,n.route,n.doc].join(" ").toLowerCase();
    return terms.every(term => description.includes(term) || searchable.get(n)?.includes(term));
  });
  const rank = n => n.name.toLowerCase() === text ? 0 : n.name.toLowerCase().includes(text) ? 1 :
    n.route?.toLowerCase().includes(text) ? 2 : n.kind === "File" ? 4 : 3;
  matches.sort((a,b) => rank(a)-rank(b));
  choices.replaceChildren(...matches.map(n => row(n,n.kind+" · "+n.path)));
  if (!matches.length) choices.append(element("p","row muted","No matching files or symbols"));
  choices.scrollTop = 0;
}

function shortest(start,end,mode) {
  const flow = new Set(["calls","requests","dispatches","reads","writes"]);
  const queue = [start], via = new Map([[start,null]]);
  for (const n of queue) {
    if (n === end) {
      const path = {nodes:[end],edges:[]};
      let at = end;
      while (via.get(at)) {
        const link = via.get(at);
        path.edges.unshift(link);
        at = otherEnd(link,at);
        path.nodes.unshift(at);
      }
      return path;
    }
    for (const link of n.links) {
      if (mode !== "any" && link.a !== n) continue;
      if (mode === "flow" && !flow.has(link.kind)) continue;
      const next = otherEnd(link,n);
      if (via.has(next)) continue;
      via.set(next,link);
      queue.push(next);
    }
  }
  return null;
}

function trace() {
  const start = vertices.get($("from").value), end = vertices.get($("to").value);
  activePath = shortest(start,end,$("mode").value);
  $("steps").replaceChildren();
  if (!activePath) {
    $("summary").textContent = "No path in this mode";
    $("steps").append(element("p","muted","Try a different endpoint or include links in both directions."));
  } else {
    const count = activePath.edges.length;
    $("summary").textContent = count === 0 ? "Same node" : count+" "+(count === 1 ? "step" : "steps");
    activePath.nodes.forEach((n,i) => {
      const e = activePath.edges[i];
      const label = e ? (e.a === n ? "↓ " : "↑ ")+e.kind+" · "+e.evidence : "Destination";
      $("steps").append(row(n,label));
    });
  }
  fit();
}

function hit(x,y) {
  let best = null, nearest = Infinity;
  for (const n of visible) {
    const dist = Math.hypot(x-n.px,y-n.py);
    if (dist < nearest && dist < Math.max(9,n.r+4)) {
      nearest = dist;
      best = n;
    }
  }
  return best ?? shownLabels.find(({rect}) => x>=rect[0] && x<=rect[2] && y>=rect[1] && y<=rect[3])?.n;
}

function hover(n,x,y) {
  if (hovered !== n) {
    hovered = n;
    draw();
  }
  const tip = $("tip");
  tip.hidden = !n || x === undefined;
  if (tip.hidden) return;
  tip.replaceChildren(element("strong","mono",n.name),
    element("small","",graph.groups[n.group]+" · "+n.degree+" neighbors"),
    element("small","",n.path+(n.kind === "File" ? "" : ":"+n.start)));
  tip.style.left = clamp(x+15,6,width-tip.offsetWidth-7)+"px";
  tip.style.top = (y+tip.offsetHeight+20>height ? y-tip.offsetHeight-12 : y+14)+"px";
}

canvas.onwheel = event => {
  event.preventDefault();
  changeZoom(Math.exp(-event.deltaY*.0015),event.offsetX,event.offsetY);
};
canvas.onpointerdown = event => {
  if (event.button !== 0 || pointer) return;
  canvas.setPointerCapture(event.pointerId);
  hover(null);
  const x = event.offsetX, y = event.offsetY;
  pointer = {id:event.pointerId,x,y,node:hit(x,y),drag:false};
};
canvas.onpointermove = event => {
  const x = event.offsetX, y = event.offsetY;
  if (!pointer) {
    const n = hit(x,y);
    canvas.style.cursor = n ? "pointer" : "grab";
    hover(n,x,y);
    return;
  }
  if (event.pointerId !== pointer.id) return;
  const dx = x-pointer.x, dy = y-pointer.y;
  if (!pointer.drag && Math.hypot(dx,dy)<4) return;
  pointer.drag = true;
  canvas.style.cursor = "grabbing";
  pointer.x = x;
  pointer.y = y;
  if (pointer.node) {
    const mx = dx / (projection.sx*zoom), my = dy / (projection.sy*zoom);
    pointer.node.x += projection.turn ? -my : mx;
    pointer.node.y += projection.turn ? mx : my;
  } else {
    panX += dx;
    panY += dy;
  }
  draw();
};
canvas.onpointerup = event => {
  if (!pointer || event.pointerId !== pointer.id) return;
  const {node,drag} = pointer;
  pointer = null;
  canvas.style.cursor = "grab";
  if (drag) return;
  if (node) inspect(node);
  else if (activePath || selected) overview();
  else if (mobile.matches) sidebar(false);
};
canvas.onpointercancel = () => {pointer = null;};
canvas.onpointerleave = () => hover(null);

$("search").oninput = search;
$("search").onfocus = search;
$("search").onkeydown = event => {
  if (!event.target.value) return;
  if (event.key === "Enter") $("matches").querySelector("button")?.click();
  if (event.key === "ArrowDown") {
    event.preventDefault();
    $("matches").querySelector("button")?.focus();
  }
};
$("matches").onkeydown = event => {
  if (event.key === "ArrowDown") event.target.nextElementSibling?.focus();
  else if (event.key === "ArrowUp") (event.target.previousElementSibling || $("search")).focus();
  else return;
  event.preventDefault();
};
document.addEventListener("pointerdown",event => {
  if (!event.target.closest(".search")) $("matches").hidden = true;
});
document.addEventListener("keydown",event => {
  if ($("source").open) return;
  if (event.key === "Escape") {
    if (!$("matches").hidden) {
      $("matches").hidden = true;
      $("search").blur();
    } else overview();
    return;
  }
  if (event.target.matches("input,select")) return;
  if (event.key === "/") {
    event.preventDefault();
    $("search").focus();
  } else if (event.target === canvas) {
    if (event.key === "+" || event.key === "=") changeZoom(1.3);
    if (event.key === "-") changeZoom(1/1.3);
    if (event.key === "0") fit();
  }
});
$("find").onclick = () => {
  const from = selected ?? vertices.get("static/index.html::sendQuery") ?? all[0];
  overview(true);
  panel("trace");
  $("from").value = from.id;
  $("mode").value = from.kind === "File" ? "any" : "flow";
  $("to").value = (vertices.get("backend/retrieval.py::hybrid_search") ?? all[0]).id;
  trace();
};
$("pathForm").onsubmit = event => {
  event.preventDefault();
  trace();
  if (mobile.matches && activePath) sidebar(false);
};
$("pathForm").onchange = trace;
$("openSource").onclick = () => source(false);
$("close").onclick = () => $("source").close();
$("focus").onclick = () => {
  isolated = !isolated;
  $("focus").textContent = isolated ? "Restore graph" : "Isolate neighbors";
  if (isolated) {
    scope = "all";
    communities.forEach((_,i) => enabled.add(i));
  }
  if (mobile.matches) sidebar(false);
  refresh();
};
$("reset").onclick = $("clear").onclick = () => overview(true);
for (const btn of document.querySelectorAll(".back")) btn.onclick = () => overview();
for (const btn of $("views").children) {
  btn.onclick = () => {
    scope = btn.dataset.view;
    overview();
  };
}
$("labels").onclick = () => {
  labels = !labels;
  $("labels").setAttribute("aria-pressed",labels);
  draw();
};
$("menu").onclick = () => sidebar(true);
$("backdrop").onclick = $("collapse").onclick = () => sidebar(false);
$("expand").onclick = () => sidebar($("panel").hidden);
$("plus").onclick = () => changeZoom(1.35);
$("minus").onclick = () => changeZoom(1/1.35);
$("fit").onclick = fit;
$("export").onclick = () => {
  const link = document.createElement("a");
  link.download = "reckon-graph.json";
  link.href = URL.createObjectURL(new Blob([JSON.stringify(graph,null,2)],{type:"application/json"}));
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href),1000);
};
const searchable = new Map();
for (const [path,code] of Object.entries(files)) {
  if (code === null) continue;
  const lines = code.toLowerCase().split("\n");
  for (const n of all.filter(node => node.path === path)) {
    searchable.set(n,lines.slice(n.start-1,n.end ?? lines.length).join("\n"));
  }
}
for (const n of [...all].sort((a,b) => a.name.localeCompare(b.name))) {
  const label = n.kind === "File" ? n.path : n.name+"  ·  "+n.path;
  for (const id of ["from","to"]) $(id).add(new Option(label,n.id));
}
mobile.onchange = () => sidebar(!mobile.matches);
layout();
overview(true);
new ResizeObserver(resize).observe(canvas);
