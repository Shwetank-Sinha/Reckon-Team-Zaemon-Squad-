/* Shared motion preferences and short, interruptible transitions. */
const uiMotion = (() => {
  const root = document.documentElement;
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  const ease = getComputedStyle(root).getPropertyValue("--ease-out").trim();
  const keyboard = () => root.classList.contains("keyboard");
  const stop = () => document.getAnimations().forEach(a => {
    if (a.effect?.getTiming().iterations === 1) a.finish();
  });
  addEventListener("keydown", () => {
    if (!keyboard()) {
      root.classList.add("keyboard");
      stop();
    }
  },true);
  addEventListener("pointerdown",()=>root.classList.remove("keyboard"),true);
  reduced.addEventListener("change",stop);

  function enter(element, from="translateY(6px)", duration=160) {
    if (!element || keyboard() || reduced.matches || !element.animate) return;
    const first = {opacity:0};
    first.transform=from;
    return element.animate([first,{opacity:1,transform:"none"}],{
      duration,easing:ease,fill:"backwards"
    });
  }

  function changeValue(element,value) {
    if (element.textContent===String(value)) return;
    const previous = element.textContent;
    element.textContent=value;
    if (previous!=="–") enter(element,"translateY(15%)",160);
  }

  function moveRow(element, distance) {
    if (keyboard() || reduced.matches || !element.animate) return;
    const y = Math.max(-48,Math.min(48,distance));
    element.animate([{transform:"translateY("+y+"px)"},{transform:"none"}],
      {duration:160,easing:ease});
  }

  // Read the visible indicator before retargeting, even if it is still travelling.
  for (const group of document.querySelectorAll(".segmented,nav[aria-label='Filter messages']")) {
    const tabs = group.matches(".segmented");
    const indicator = document.createElement("span");
    indicator.className = "indicator";
    indicator.setAttribute("aria-hidden","true");
    group.append(indicator);
    group.classList.add("ready");
    const buttons = [...group.querySelectorAll("button")];
    function align(animate) {
      const active = group.querySelector(tabs ? ".active" : "[aria-pressed=true]");
      if (!active) return;
      if (tabs) buttons.forEach(b=>b.setAttribute("aria-pressed",String(b===active)));
      const old = indicator.getBoundingClientRect();
      indicator.getAnimations().forEach(a=>a.cancel());
      indicator.style.width = active.offsetWidth+"px";
      indicator.style.height = active.offsetHeight+"px";
      if (!tabs) indicator.style.color = getComputedStyle(active).getPropertyValue("--accent");
      const transform = "translate("+active.offsetLeft+"px,"+active.offsetTop+"px)";
      indicator.style.transform = transform;
      if (!animate || keyboard() || reduced.matches) return;
      const target = indicator.getBoundingClientRect();
      if (!target.width || !target.height) return;
      const x = old.left-target.left+(old.width-target.width)/2;
      const y = old.top-target.top+(old.height-target.height)/2;
      const from = transform+" translate("+x+"px,"+y+"px) scale("+old.width/target.width+","+old.height/target.height+")";
      indicator.animate([{transform:from},{transform}],{duration:200,easing:ease});
    }
    new MutationObserver(()=>align(true)).observe(group,{
      subtree:true,attributes:true,attributeFilter:[tabs ? "class" : "aria-pressed"]
    });
    if (!tabs) new MutationObserver(()=>align(false)).observe(root,{attributeFilter:["data-theme"]});
    const resize = new ResizeObserver(()=>align(false));
    resize.observe(group);
    buttons.forEach(b=>resize.observe(b));
    align(false);
  }
  enter(document.querySelector(".login main"),"translateY(6px)",200);
  return {enter,changeValue,moveRow};
})();
