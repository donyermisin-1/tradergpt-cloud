'use strict';

// Everything stays inside Telegram's webview. No external browser, screen
// capture, microphone, broker page or Telegram account details are involved.
function createFloat({change, tick}) {
  let win, card, video, canvas, stream, frame = '', error = '', viewingLast = false;
  let noDoc = false, noVideo = false, starting = false, latest, timer;
  const colors = {up:'#65dfb1', down:'#ff8c88', wait:'#f7ce77', muted:'#c3c5cb'};
  const docOK = () => !noDoc && window.isSecureContext &&
    typeof window.documentPictureInPicture?.requestWindow === 'function';
  const videoOK = () => !noVideo && document.pictureInPictureEnabled &&
    typeof window.HTMLVideoElement?.prototype.requestPictureInPicture === 'function' &&
    typeof window.HTMLCanvasElement?.prototype.captureStream === 'function';
  const active = () => !!((win && !win.closed) || (video && document.pictureInPictureElement === video));

  function options() {
    const hasDoc = docOK(), supported = hasDoc || !!videoOK();
    const help = active() ? win ?
      'Tap Last call in the floating window to see it again. Keep the Mini App open.' :
      'Your floating signal is on. Use the system return button to reopen Telegram.' :
      error || (hasDoc ? 'Open a small live signal above other apps. Tap Last call to see it again.' :
        supported ? 'Use the device’s picture-in-picture view. It shows only the signal and its UTC time.' :
        'This Telegram client can’t float a window over other apps. Use Telegram notification banners or pin the signal inside Telegram.');
    return {supported, help, active: active(), starting};
  }

  function node(doc, name, text, cls) {
    const el = doc.createElement(name);
    el.textContent = text;
    el.className = cls || '';
    return el;
  }

  function render(data) {
    if (data.id && latest?.id !== data.id) viewingLast = false;
    latest = data;
    if (!active()) return;
    const info = viewingLast && data.last ? data.last : data;
    if (win && card) {
      win.document.body.dataset.tone = info.tone;
      card.title.textContent = viewingLast ? (data.last?.active ? 'Current call' : 'Past call · not live') :
        'EUR/USD OTC · 5s';
      card.side.textContent = info.side;
      card.time.textContent = info.time;
      card.recall.hidden = !data.last;
      card.recall.textContent = viewingLast ? 'Back to live' : 'Last call';
    }
    if (!canvas || !video) return;
    const key = [info.side, info.time, info.tone].join('/');
    if (frame === key) return;
    frame = key;
    const pen = canvas.getContext('2d');
    pen.fillStyle = '#151619';
    pen.fillRect(0, 0, 720, 360);
    pen.fillStyle = colors[info.tone];
    pen.fillRect(0, 0, 11, 360);
    pen.fillStyle = '#dedfe4';
    pen.font = '600 32px "Segoe UI", sans-serif';
    pen.fillText('EUR/USD OTC  ·  5s', 40, 73);
    pen.fillStyle = colors[info.tone];
    pen.font = 'bold 104px "Segoe UI", sans-serif';
    pen.fillText(info.side, 36, 210, 655);
    pen.fillStyle = '#efede8';
    pen.font = '500 32px "Segoe UI", sans-serif';
    pen.fillText(info.time, 40, 304, 650);
  }

  function cleanupVideo() {
    if (stream) stream.getTracks().forEach(track => track.stop());
    if (video) {
      video.pause();
      video.srcObject = null;
      video.remove();
    }
    stream = video = canvas = null;
    frame = '';
  }

  async function openDoc() {
    const popup = await window.documentPictureInPicture.requestWindow({width: 315, height: 166});
    win = popup;
    popup.addEventListener('pagehide', () => {
      popup.clearInterval(timer);
      if (win === popup) {
        win = card = null;
        change();
      }
    }, {once:true});
    const doc = popup.document;
    doc.title = 'EUR/USD OTC · 5s';
    const link = doc.createElement('link');
    link.rel = 'stylesheet';
    link.href = document.getElementById('theme').href;
    doc.head.append(link);
    doc.body.className = 'pip';
    card = {title:node(doc,'h1','EUR/USD OTC · 5s'), side:node(doc,'strong','…'),
      time:node(doc,'span','', 'timer'), recall:node(doc,'button','Last call')};
    const header = node(doc,'div','','pair');
    header.append(card.title, card.recall);
    doc.body.append(header, card.side, card.time);
    card.recall.onclick = () => {
      viewingLast = !viewingLast;
      tick();
      if (latest) render(latest);
    };
    timer = popup.setInterval(tick, 140);
  }

  async function openVideo() {
    canvas = document.createElement('canvas');
    canvas.width = 720;
    canvas.height = 360;
    const player = document.createElement('video');
    video = player;
    player.muted = player.playsInline = true;
    player.setAttribute('aria-hidden','true');
    player.className = 'floatSource';
    document.body.append(player);
    // Only the canvas above is captured, never the user's screen.
    stream = canvas.captureStream(8);
    player.srcObject = stream;
    canvas.getContext('2d').fillRect(0, 0, 720, 360);
    await player.play();
    await player.requestPictureInPicture();
    player.addEventListener('leavepictureinpicture', () => {
      if (video === player) { cleanupVideo(); change(); }
    }, {once:true});
  }

  async function toggle() {
    if (starting) return;
    if (win) { win.close(); return; }
    if (active()) {
      try { await document.exitPictureInPicture(); } catch {}
      return;
    }
    starting = true;
    viewingLast = false;
    error = '';
    const useDoc = docOK();
    try {
      if (useDoc) await openDoc();
      else if (videoOK()) await openVideo();
      else throw Error('Unavailable');
    } catch {
      if (win) win.close();
      cleanupVideo();
      if (useDoc) noDoc = true;
      else noVideo = true;
      error = videoOK() ? 'This client blocked the window. Tap again to try video picture-in-picture.' :
        'Telegram blocked the overlay here. Use notification banners or pin the signal inside Telegram.';
    } finally {
      starting = false;
      change();
    }
  }

  return {active, options, render, toggle};
}
