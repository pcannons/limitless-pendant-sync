const PENDANT = "http://127.0.0.1:8766/api/playing";
const STILL_PLAYING = "still-playing";
const TITLE_SETTLE_MS = 10_000;
const TOLD_KEY = "toldTabs";
const retitling = new Set();

const sounding = tab => Boolean(tab.audible) && !tab.mutedInfo?.muted;

async function getTold() {
  const data = await chrome.storage.session.get(TOLD_KEY).catch(() => ({}));
  return new Set(Array.isArray(data[TOLD_KEY]) ? data[TOLD_KEY] : []);
}

async function setTold(ids) {
  await chrome.storage.session.set({[TOLD_KEY]: [...ids]}).catch(() => {});
}

async function isMacRecording() {
  try {
    const r = await fetch(PENDANT, {signal: AbortSignal.timeout(2000)});
    if (!r.ok) return false;
    const data = await r.json();
    return data?.ok === true && data?.recording === true;
  } catch {
    return false;
  }
}

async function postPlaying(payload) {
  await fetch(PENDANT, {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(payload),
    signal: AbortSignal.timeout(2000),
  }).catch(() => {});
}

async function tellStart(tab) {
  const told = await getTold();
  told.add(tab.id);
  await setTold(told);
  await postPlaying({tab: tab.id, audible: true, title: tab.title || "", url: tab.url || ""});
}

async function tellStopIfTold(id) {
  const told = await getTold();
  if (!told.delete(id)) return;
  await setTold(told);
  await postPlaying({tab: id, audible: false});
}

function setIndicator(noting) {
  const v = noting ? "on" : "off";
  chrome.action.setIcon({path: {16: `icons/${v}-16.png`, 32: `icons/${v}-32.png`}});
  chrome.action.setTitle({title: noting ? "Pendant · noting playing tab" : "Pendant"});
}

function retitleSoon(id) {
  if (retitling.has(id)) return;
  retitling.add(id);
  setTimeout(async () => {
    retitling.delete(id);
    const tab = await chrome.tabs.get(id).catch(() => null);
    if (tab && sounding(tab) && await isMacRecording()) await tellStart(tab);
  }, TITLE_SETTLE_MS);
}

// Repeated every minute while anything plays: the Mac forgets a tab it has not heard about for a while,
// so a "stopped" message that never arrived cannot name later recordings, and turning Mac recording on
// mid-playback starts noting the playing tab within a minute.
async function sayWhatsPlaying() {
  const tabs = (await chrome.tabs.query({audible: true})).filter(sounding);
  if (!tabs.length) {
    setIndicator(false);
    chrome.alarms.clear(STILL_PLAYING);
    return;
  }
  if (!(await chrome.alarms.get(STILL_PLAYING))) {
    chrome.alarms.create(STILL_PLAYING, {periodInMinutes: 1});
  }
  const recording = await isMacRecording();
  setIndicator(recording);
  if (!recording) return;
  const told = await getTold();
  for (const tab of tabs) told.add(tab.id);
  await setTold(told);
  await Promise.all(
    tabs.map(tab => postPlaying({tab: tab.id, audible: true, title: tab.title || "", url: tab.url || ""}))
  );
}

chrome.tabs.onUpdated.addListener(async (id, change, tab) => {
  if ("audible" in change || "mutedInfo" in change) {
    if (!sounding(tab)) await tellStopIfTold(id);
    await sayWhatsPlaying();
  } else if (sounding(tab) && change.url) {
    if (await isMacRecording()) await tellStart(tab);
  } else if (sounding(tab) && change.title) {
    retitleSoon(id);
  }
});
chrome.tabs.onRemoved.addListener(async id => {
  await tellStopIfTold(id);
  await sayWhatsPlaying();
});
chrome.alarms.onAlarm.addListener(alarm => { if (alarm.name === STILL_PLAYING) sayWhatsPlaying(); });
chrome.runtime.onStartup.addListener(sayWhatsPlaying);
chrome.runtime.onInstalled.addListener(sayWhatsPlaying);
