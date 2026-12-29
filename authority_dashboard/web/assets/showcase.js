const demo = document.getElementById("demo");
const playback = document.getElementById("playback");
const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
const ambient = document.querySelector(".ambient");
const context = ambient.getContext("2d");

// A tiny, softened copy of the current frame supplies the page's ambient color.
function paintAmbient() {
  if (!context || demo.readyState < HTMLMediaElement.HAVE_CURRENT_DATA) return;
  context.filter = "blur(2px)";
  context.drawImage(demo, 0, 0, ambient.width, ambient.height);
}

function syncButton() {
  playback.classList.toggle("playing", !demo.paused);
  playback.setAttribute("aria-label", demo.paused ? "Play background video" : "Pause background video");
}

function play() {
  demo.muted = true;
  demo.play().catch(syncButton);
}

function followPreference() {
  if (reducedMotion.matches) demo.pause();
  else play();
}

demo.addEventListener("timeupdate", paintAmbient);
demo.addEventListener("playing", syncButton);
demo.addEventListener("pause", syncButton);
demo.addEventListener("error", () => { playback.hidden = true; });
playback.addEventListener("click", () => demo.paused ? play() : demo.pause());
reducedMotion.addEventListener("change", followPreference);
playback.hidden = Boolean(demo.error);
followPreference();
