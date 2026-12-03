const $ = id => document.getElementById(id);
const esc = s => String(s).replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));

function where(url) {
  try {
    const u = new URL(url);
    const path = u.pathname === "/" ? "" : u.pathname;
    return `${esc(u.host.replace(/^www\./, ""))}<em>${esc(path)}</em>`;
  } catch { return esc(url); }
}

// The browser's own stored icon for a page, so the popup asks no website for anything.
const cachedIcon = url => `${chrome.runtime.getURL("/_favicon/")}?pageUrl=${encodeURIComponent(url)}&size=32`;

async function showPlaying() {
  const tabs = (await chrome.tabs.query({audible: true})).filter(t => !t.mutedInfo?.muted);
  document.body.classList.toggle("quiet", !tabs.length);
  if (!tabs.length) {
    $("now").innerHTML = `<div class="idle"><div class="label">Nothing playing</div>
      <p>Chrome is quiet</p><small>While Mac recording is on, Pendant notes which tab plays sound.</small></div>`;
    return;
  }
  $("now").innerHTML = `<div class="label"><span class="eq"><i></i><i></i><i></i></span>Playing now</div>` +
    tabs.map(t => `<button class="tab" data-id="${t.id}" data-win="${t.windowId}" title="Go to this tab">
      <img src="${esc(cachedIcon(t.url || ""))}" alt="">
      <span class="title">${esc(t.title || "Untitled tab")}</span><span class="host">${where(t.url || "")}</span></button>`).join("");
  for (const img of document.querySelectorAll(".tab img")) img.onerror = () => img.replaceWith(Object.assign(document.createElement("span"), {className: "blank"}));
  for (const b of document.querySelectorAll(".tab")) b.onclick = () => {
    chrome.tabs.update(+b.dataset.id, {active: true});
    chrome.windows.update(+b.dataset.win, {focused: true});
    window.close();
  };
}

async function checkMac() {
  const mac = $("mac");
  try {
    const r = await fetch("http://127.0.0.1:8766/api/playing", {signal: AbortSignal.timeout(2500)});
    if (!r.ok) throw new Error();
    const recording = (await r.json()).recording;
    mac.dataset.state = recording ? "up" : "off";
    mac.querySelector("b").textContent = recording ? "Mac recording on" : "Mac recording off";
    if (!recording) $("why").textContent = "Mac recording is off, so no tab is noted and nothing is recorded.";
  } catch {
    mac.dataset.state = "down";
    mac.querySelector("b").textContent = "Mac not reachable";
    $("why").textContent = "Pendant's Mac server isn't answering, so Chrome recordings will be labeled simply as Chrome.";
    $("why").classList.add("bad");
  }
}

showPlaying();
checkMac();
chrome.tabs.onUpdated.addListener((id, change) => { if ("audible" in change || "mutedInfo" in change || change.title || change.url) showPlaying(); });
chrome.tabs.onRemoved.addListener(() => showPlaying());
