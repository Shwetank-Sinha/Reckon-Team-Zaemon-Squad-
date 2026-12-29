const $ = id => document.getElementById(id);
const paths = {
  person:"M15 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0 M3 21v-2a5 5 0 0 1 5-5h5 M19 12v8m-4-4h8",
  shield:"M12 3 4 6v6q0 6 8 10 8-4 8-10V6z M9 12l2 2 4-5",
  mail:"M3 5h18v14H3z M3 6l9 7 9-7",
  flag:"M5 21V4q4-2 8 0t7 0v10q-3 2-7 0t-8 0",
  chat:"M6 4h12q3 0 3 3v8q0 3-3 3h-9l-5 3v-4q-2-1-2-3V8q0-4 4-4z M7 9h9 M7 13h5",
  calendar:"M4 5h16v16H4z M4 10h16 M8 3v4 M16 3v4",
  exit:"M10 4H4v16h6 M9 12h12m-5-5 5 5-5 5",
  bell:"M5 16h14q-2-2-2-7a5 5 0 0 0-10 0q0 5-2 7 M10 20q2 2 4 0 M12 2v2",
  close:"M5 5l14 14M19 5 5 19",
  search:"M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0 M15 15l6 6",
  left:"M15 5l-7 7 7 7", right:"M9 5l7 7-7 7"
};
function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg","svg");
  const path = document.createElementNS(svg.namespaceURI,"path");
  for (const [k,v] of Object.entries({viewBox:"0 0 24 24",fill:"none",stroke:"currentColor",
      "stroke-width":"1.75","stroke-linecap":"round","stroke-linejoin":"round","aria-hidden":"true"}))
    svg.setAttribute(k,v);
  path.setAttribute("d",paths[name]);
  svg.append(path);
  return svg;
}
document.querySelectorAll("[data-icon]").forEach(n=>n.append(icon(n.dataset.icon)));
function node(tag,cls,...children) {
  const n = document.createElement(tag);
  n.className = cls;
  n.append(...children);
  return n;
}
function button(label,cls,action,symbol) {
  const b = node("button",cls,symbol ? icon(symbol) : label);
  b.onclick = action;
  if (symbol) { b.title = label; b.setAttribute("aria-label",label); }
  return b;
}
const flagLabel = {blocked:"Blocked attempt",suspected:"Suspected breach"};
const statusLabel = {open:"Open", acknowledged:"Acknowledged",resolved:"Resolved",note:"Note"};
const mobile = matchMedia("(max-width:740px)");
let view = "all", pages = [0], current = null, latest = -1, revision = -1;
let feedSeq = 0, detailSeq = 0, signature = "", feedRows = [];
let through = null;
const drafts = new Map();
const timeText = seconds => new Date(seconds*1000).toLocaleTimeString([], {hour:"2-digit",minute:"2-digit"});
const stamp = seconds => new Date(seconds*1000).toLocaleDateString([], {day:"numeric",month:"short",year:"numeric"}) + " · " + timeText(seconds);
function avatar(name) {
  const initials = name.split(/\s+/).slice(0,2).map(word=>word[0]).join("").toUpperCase();
  return node("span","avatar a"+(name.charCodeAt(0)%5),initials);
}
function badge(level) {
  return node("span","badge "+level,icon(level==="blocked"?"shield":"flag"),flagLabel[level]);
}
async function api(url,body) {
  const res = await fetch(url,body ? {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)} : {});
  if (res.status===401) location.replace("/login/admin");
  if (!res.ok) throw new Error("Request failed");
  return res.json();
}
let timer, audio;
function toast(text,action,turn=0) {
  clearTimeout(timer);
  $("toast").dataset.turn=turn;
  $("toast").classList.toggle("confirmation",!action);
  $("toast").textContent = text;
  $("toast").hidden = false;
  $("toast").onclick = () => { $("toast").hidden = true; action?.(); };
  timer = setTimeout(()=>$("toast").hidden=true,action ? 5500 : 2200);
}
function announce(data) {
  const alerts = data.changes.filter(c=>c.severity==="blocked" || c.severity==="suspected");
  const flags = alerts.reduce((sum,c)=>sum+c.n,0);
  if (!flags) return;
  const text = flags+" new guardrail alert"+(flags===1?"":"s");
  const latestFlag = Math.max(...alerts.map(c=>c.latest));
  toast(text,()=>select(latestFlag),latestFlag);
  if ($("desktop").checked && window.Notification?.permission==="granted") {
    try { new Notification("RECKON", {body:text}); } catch { $("desktop").checked=false; }
  }
  if (flags && $("sound").checked && audio) {
    const tone = audio.createOscillator(), level = audio.createGain();
    tone.frequency.value=660;
    level.gain.setValueAtTime(.08,audio.currentTime);
    level.gain.exponentialRampToValueAtTime(.001,audio.currentTime+.22);
    tone.connect(level).connect(audio.destination);
    tone.start(); tone.stop(audio.currentTime+.24);
  }
}
function renderList(data) {
  const list = $("items");
  const next = JSON.stringify(data.items);
  if (signature===next) return;
  const firstPaint = !signature;
  signature = next;
  const focused = document.activeElement?.dataset.turn;
  const positions = new Map(Array.from(list.querySelectorAll(".item"),el=>[el.dataset.turn,el.getBoundingClientRect().top]));
  list.replaceChildren();
  if (!data.items.length) {
    const message = latest > through ? "No messages match these filters." : "New employee chats will appear here.";
    const empty = node("div","empty",icon("mail"),message);
    if (through) empty.append(button("Restore earlier activity","text",()=>$("reset-data").click()));
    list.append(empty);
  }
  for (const row of data.items) {
    const item = button("","item",()=>select(row.id));
    item.dataset.turn = row.id;
    const date = new Date(row.created*1000);
    const when = date.toDateString()===new Date().toDateString() ? timeText(row.created) :
      date.toLocaleDateString([],{day:"numeric",month:"short"});
    const copy = node("span","copy",
      node("span",row.unread?"row unread":"row",node("strong","",row.employee),node("time","push",when)),
      node("span","preview",row.preview));
    if (row.unread) item.title = "Unread";
    if (row.severity!=="normal") copy.append(badge(row.severity));
    if (row.status==="resolved" || row.status==="acknowledged")
      copy.append(node("span","badge neutral",statusLabel[row.status]));
    if (row.failed) copy.append(node("span","badge neutral","Failed"));
    item.append(avatar(row.employee),copy);
    list.append(item);
    if (item.dataset.turn===focused) item.focus({preventScroll:true});
  }
  if (!firstPaint) {
    for (const item of list.querySelectorAll(".item")) {
      const before = positions.get(item.dataset.turn);
      const top = item.getBoundingClientRect().top;
      if (top>innerHeight || top< -120) continue;
      if (before===undefined) uiMotion.enter(item,"translateY(-6px)",200);
      else if (Math.abs(before-top)>1) uiMotion.moveRow(item,before-top);
    }
  }
  highlight();
}
function highlight() {
  for (const item of $("items").querySelectorAll("button"))
    item.classList.toggle("active",Number(item.dataset.turn)===current);
}
async function refresh(reset=false) {
  const seq = ++feedSeq;
  const params = new URLSearchParams({view, search:$("search").value, status:$("status").value,
    before:pages.at(-1),since:latest});
  if ($("date").value) {
    const day = new Date($("date").value+"T00:00");
    params.set("start",day.getTime()/1000);
    params.set("end",day.setDate(day.getDate()+1)/1000);
  }
  try {
    const data = await api("/authority/feed?"+params);
    if (seq!==feedSeq) return;
    const scopeChanged = through!==null && through!==data.through;
    through=data.through;
    $("reset-data").disabled=false;
    if (scopeChanged) {
      // A reset or restore in any tab invalidates pagination and the selected thread.
      clearDetail();
      delete $("detail").dataset.turn;
      if (mobile.matches) $("detail").replaceChildren();
      if (Number($("toast").dataset.turn || 0)<=through) $("toast").hidden=true;
      $("items").replaceChildren();
      $("pages").hidden=true;
      signature="";
      view="all";
      pages=[0];
      document.querySelectorAll("[data-view]").forEach(b=>b.setAttribute("aria-pressed",b.dataset.view===view));
      $("search").value=$("status").value=$("date").value="";
      $("date-label").textContent="All dates";
      $("clear-date").hidden=true;
      if (params.get("view")!=="all" || params.get("search") || params.get("status") ||
          params.has("start") || Number(params.get("before"))) return refresh(true);
      reset=true;
    }
    $("live").textContent="Live"; $("live").className="push";
    $("account").textContent=data.name;
    $("offline").hidden=!data.offline;
    if (!$("profile-icon").firstChild) $("profile-icon").append(avatar(data.name));
    const changed = latest!==data.latest || revision!==data.revision;
    latest=data.latest; revision=data.revision;
    announce(data);
    for (const [key,n] of Object.entries(data.counts)) {
      uiMotion.changeValue($(key),n);
    }
    document.title=(data.counts.unread ? "("+data.counts.unread+") " : "")+"Chat activity · RECKON";
    feedRows=data.items;
    renderList(data);
    $("pages").hidden=!data.more && pages.length===1;
    $("newer").disabled=pages.length===1;
    $("older").disabled=!data.more;
    if (reset || (!current && changed)) {
      $("items").scrollTop=0;
      if (feedRows.length && !mobile.matches) select(feedRows[0].id,false);
      else clearDetail();
    } else if (changed && !$("note")?.matches(":focus")) select(current,false);
  } catch {
    if (seq===feedSeq) {
      $("live").textContent="Reconnecting"; $("live").className="push off";
    }
  }
}
function clearDetail() {
  detailSeq++;
  current=null;
  $("workspace").classList.remove("open");
  document.querySelectorAll("header,.titlebar,nav").forEach(e=>e.inert=false);
  $("workspace").querySelector("aside").inert=false;
  if (!mobile.matches) {
    delete $("detail").dataset.turn;
    $("detail").replaceChildren(node("div","empty",icon("chat"),node("h2","","Conversation review"),"Select a message to see the reply and any guardrail alerts."));
  }
  highlight();
}
async function select(id,read=true) {
  if (read && $("toast").classList.contains("confirmation")) $("toast").hidden=true;
  const seq = ++detailSeq;
  const same = $("detail").dataset.turn===String(id);
  current=id;
  highlight();
  $("detail").setAttribute("aria-busy","true");
  if (!same) $("detail").querySelector("footer")?.setAttribute("inert","");
  try {
    const result = await api("/authority/turn/"+id);
    if (seq!==detailSeq) return;
    if (read && !result.seen) {
      await api("/authority/turn/"+id,{status:"read"});
      if (seq!==detailSeq) return;
      result.seen=true;
      refresh();
    }
    renderDetail(result,same);
    if (read && mobile.matches) {
      $("workspace").classList.add("open");
      document.querySelectorAll("header,.titlebar,nav").forEach(e=>e.inert=true);
      $("workspace").querySelector("aside").inert=true;
      $("detail").querySelector(".back").focus({preventScroll:true});
    }
  } catch {
    if (seq===detailSeq) {
      clearDetail();
      toast("Could not load this message. Click to retry.",()=>select(id),id);
    }
  } finally {
    if (seq===detailSeq || !current) $("detail").removeAttribute("aria-busy");
  }
}
function renderDetail(t,same) {
  const previous = Number($("detail").dataset.turn);
  $("detail").dataset.turn=t.id;
  const oldScroll = same ? $("detail").querySelector(".body")?.scrollTop : 0;
  const head = node("div","row detailHead",button("Back to inbox","icon back",clearDetail,"left"),
    avatar(t.employee),node("div","",node("h2","",t.employee),node("small","",stamp(t.created))));
  const controls = node("div","row push");
  for (const [key,sym,label] of [["previous","left","Previous message in conversation"],["next","right","Next message in conversation"]]) {
    const b = button(label,"icon",()=>select(t[key]),sym);
    b.disabled=!t[key];
    controls.append(b);
  }
  if (t.previous || t.next) head.append(controls);
  const body = node("div","body");
  if (t.evidence.length) {
    const banner = node("div","notice "+t.severity,
      node("strong","row",icon(t.severity==="blocked"?"shield":"flag"),flagLabel[t.severity],
        node("small","push",statusLabel[t.status])));
    t.evidence.forEach(line=>banner.append(node("div","",line)));
    body.append(banner);
  }
  body.append(node("div","message",avatar(t.employee),node("div","",node("strong","",t.employee),node("p","",t.query))));
  for (const reply of t.replies) {
    const p = node("p","");
    reply.answer.split(/(\*\*[^*\n]+\*\*)/g).forEach((part,i)=>p.append(i%2?node("strong","",part.slice(2,-2)):part));
    const mark=node("span","reply-icon",icon("chat"));
    if (reply.mode!=="baseline") mark.classList.add("optimized");
    body.append(node("div","message reply",mark,node("div","",node("strong","",reply.mode==="baseline"?"Baseline":"RECKON"),p)));
  }
  if (t.failed) body.append(node("p","notice neutral","The request failed. Some replies may be missing."));
  for (const r of t.reviews) body.append(node("div","review",
    node("strong","",r.reviewer+" · "+statusLabel[r.status])," ",node("small","",stamp(r.created)),node("p","",r.note)));
  const note = node("textarea","");
  note.id="note"; note.rows=1; note.maxLength=2000;
  note.placeholder="Add a note for reviewers…";
  note.setAttribute("aria-label","Review note");
  note.value=drafts.get(t.id)||"";
  const actions = node("div","row");
  const save = async status => {
    const text = status==="read" ? "" : note.value;
    actions.querySelectorAll("button").forEach(b=>b.disabled=true);
    note.disabled=true;
    try {
      await api("/authority/turn/"+t.id,{status,note:text});
      if (text) drafts.delete(t.id);
      if (current===t.id) await select(t.id,false);
      refresh();
      if (status!=="read") toast(status==="note"?"Note saved":"Review updated");
    } catch {
      actions.querySelectorAll("button").forEach(b=>b.disabled=false);
      note.disabled=false;
      toast("Could not save. Please try again.");
    }
  };
  const saveNote = button("Save note","text",()=>save("note"));
  note.oninput=()=>{drafts.set(t.id,note.value);saveNote.hidden=!note.value.trim();};
  saveNote.hidden=!note.value.trim();
  if (!t.seen) actions.append(button("Mark read","text",()=>save("read")));
  actions.append(saveNote,node("span","push"));
  if (t.status==="open") actions.append(button("Acknowledge","",()=>save("acknowledged")));
  if (t.status==="open" || t.status==="acknowledged") actions.append(button("Resolve","primary",()=>save("resolved")));
  if (t.status==="resolved") actions.append(button("Reopen","",()=>save("open")));
  $("detail").replaceChildren(head,body,node("footer","",node("label","","Review note",note),actions));
  body.scrollTop=oldScroll||0;
  if (!same) {
    uiMotion.enter(head,"translateY(3px)",160);
    uiMotion.enter(body,"translateX("+(t.id<previous ? 6 : -6)+"px)",160);
  }
}
function filter() {
  pages=[0];
  refresh(true);
}
document.querySelectorAll("[data-view]").forEach(b=>b.onclick=()=>{
  view=b.dataset.view;
  document.querySelectorAll("[data-view]").forEach(n=>n.setAttribute("aria-pressed",n===b));
  filter();
});
$("search").oninput=filter;
$("status").onchange=filter;
$("date").onchange=()=>{
  $("date-label").textContent=$("date").value||"All dates";
  $("clear-date").hidden=!$("date").value;
  filter();
};
$("clear-date").onclick=()=>{ $("date").value=""; $("date").onchange(); };
$("older").onclick=()=>{pages.push(feedRows.at(-1).id);refresh(true);};
$("newer").onclick=()=>{pages.pop();refresh(true);};
$("reset-data").onclick=()=>{
  const snapshot=latest;
  const dialog=$("reset-dialog");
  const confirm=$("reset-confirm"), restore=$("restore-history");
  const error=$("reset-error");
  error.hidden=true;
  restore.hidden=!through;
  confirm.disabled=snapshot<=through;
  async function apply(action) {
    confirm.disabled=restore.disabled=$("reset-cancel").disabled=true;
    dialog.oncancel=event=>event.preventDefault();
    try {
      await api("/authority/reset",{action,through:snapshot});
      dialog.close();
      await refresh();
      if ($("toast").hidden) toast(action==="reset"?"Dashboard reset":"History restored");
    } catch {
      error.textContent="Could not update your dashboard. Refresh and try again.";
      error.hidden=false;
    } finally {
      dialog.oncancel=null;
      confirm.disabled=snapshot<=through;
      restore.disabled=$("reset-cancel").disabled=false;
    }
  }
  confirm.onclick=()=>apply("reset");
  restore.onclick=()=>apply("restore");
  dialog.showModal();
};
$("reset-cancel").onclick=()=>$("reset-dialog").close();
$("add").onclick=()=>$("employee").showModal();
$("cancel").onclick=()=>$("employee").close();
$("employee").onclose=()=>{
  $("new-account").reset();
  $("error").textContent="";
};
$("new-account").onsubmit=async event=>{
  event.preventDefault();
  const button=event.target.querySelector(".primary");
  button.disabled=true;
  try {
    const res=await fetch("/auth/employee/create",{
      method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify({name:$("employee-name").value,password:$("employee-password").value})
    });
    if (res.status===401) location.replace("/login/admin");
    else if (!res.ok) $("error").textContent=(await res.json()).detail;
    else {
      $("employee").close();
      toast("Employee account created");
    }
  } catch { $("error").textContent="Could not create the account. Try again."; }
  finally { button.disabled=false; }
};
$("settings").onclick=()=>$("preferences").showModal();
$("desktop").checked=localStorage.desktop==="yes" && window.Notification?.permission==="granted";
$("desktop").onchange=async()=>{
  if ($("desktop").checked && await window.Notification?.requestPermission()!=="granted") {
    $("desktop").checked=false;
    $("permission").textContent="Desktop alerts are unavailable. Check browser permissions.";
  }
  localStorage.desktop=$("desktop").checked?"yes":"no";
};
$("sound").onchange=async()=>{
  if ($("sound").checked) {
    audio ??= new AudioContext();
    await audio.resume();
  }
};
$("logout").onclick=async()=>{
  try { await api("/auth/admin/logout",{}); location.replace("/login/admin"); }
  catch {toast("Could not sign out. Try again.");}
};
addEventListener("pageshow",e=>{if(e.persisted) location.reload();});
mobile.onchange=()=>{clearDetail();refresh(true);};
refresh(true);
setInterval(()=>refresh(),3000);
