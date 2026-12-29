// The wallpaper is local and static. Only the rounded rims need a displacement field.
(() => {
  const lenses = [...document.querySelectorAll(".lens")];
  const solid = matchMedia("(prefers-reduced-transparency: reduce), (prefers-contrast: more), (forced-colors: active)");
  const tracking = matchMedia("(hover: hover) and (pointer: fine) and (prefers-reduced-motion: no-preference)");
  for (const lens of lenses) {
    lens.addEventListener("pointermove", event => {
      if (!tracking.matches || solid.matches) return;
      const box = lens.getBoundingClientRect();
      lens.style.setProperty("--light-x", (event.clientX - box.left) + "px");
    });
    lens.addEventListener("pointerleave", () => lens.style.removeProperty("--light-x"));
  }

  if (!/Chrome\//.test(navigator.userAgent) || !CSS.supports("backdrop-filter","url(#rim)")) return;
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns,"svg");
  svg.setAttribute("width","0");
  svg.setAttribute("height","0");
  svg.setAttribute("aria-hidden","true");
  svg.style.cssText = "position:absolute;width:0;height:0";
  document.body.append(svg);

  // The gradient of a softened inset rectangle points inwards at the rim.
  // Encode its two slopes as red and green, neutral in the centre. Keep the
  // entire calculation in SVG so it needs no data URLs or external images.
  function field(w,h,bezel) {
    return `<feFlood x="4" y="4" width="${w-8}" height="${h-8}" flood-color="white" result="plate"/>
          <feGaussianBlur in="plate" stdDeviation="4" result="soft"/>
          <feOffset in="soft" dx="-3" result="left"/>
          <feOffset in="soft" dx="3" result="right"/>
          <feOffset in="soft" dy="-3" result="up"/>
          <feOffset in="soft" dy="3" result="down"/>
          <feComposite in="left" in2="right" operator="arithmetic" k2="1" k3="-1" k4=".5" result="dx"/>
          <feComposite in="up" in2="down" operator="arithmetic" k2="1" k3="-1" k4=".5" result="dy"/>
          <feColorMatrix in="dx" values="0 0 0 1 0  0 0 0 0 0  0 0 0 0 0  0 0 0 0 1" result="red"/>
          <feColorMatrix in="dy" values="0 0 0 0 0  0 0 0 1 0  0 0 0 0 0  0 0 0 0 1" result="green"/>
          <feBlend in="red" in2="green" mode="screen" result="rim"/>
          <feDisplacementMap in="SourceGraphic" in2="rim" scale="${bezel}" xChannelSelector="R" yChannelSelector="G"/>`;
  }

  // Identical controls share a filter. Rebuild after resizing, never during a press.
  let resizeTimer;
  function update() {
    const area = innerWidth * innerHeight;
    let budget = area * .35;
    const used = new Set();
    for (const lens of lenses) {
      const w = lens.offsetWidth, h = lens.offsetHeight;
      const r = Math.min(w/2,h/2,parseFloat(getComputedStyle(lens).borderTopLeftRadius));
      if (solid.matches || !r || w*h > Math.min(area*.15,budget,260000)) {
        lens.style.removeProperty("--optics");
        continue;
      }
      budget -= w*h;
      const id = "rim-"+w+"-"+h+"-"+Math.round(r);
      if (!document.getElementById(id)) {
        const bezel = Math.min(22,Math.round(r*.75));
        const defs = document.createElementNS(ns,"defs");
        defs.innerHTML = `
          <filter id="${id}" color-interpolation-filters="sRGB" x="0" y="0" width="100%" height="100%">
            ${field(w,h,bezel)}
          </filter>`;
        svg.append(defs);
      }
      used.add(id);
      lens.style.setProperty("--optics","blur(2px) saturate(155%) url(#"+id+")");
    }
    for (const defs of [...svg.children]) if (!used.has(defs.lastElementChild.id)) defs.remove();
  }
  const observer = new ResizeObserver(() => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(update,100);
  });
  for (const lens of lenses) observer.observe(lens);
  observer.observe(document.documentElement);
  solid.addEventListener("change",update);
  update();
})();
