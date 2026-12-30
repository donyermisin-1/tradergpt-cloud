'use strict';

// The only surfaces are Telegram's webview and its native PiP APIs.
// No external viewer, popup link, screen capture, identity, trade amounts or broker page.
function createFloat({change, tick, desktop = false}) {
  let win, card, video, canvas, stream, latest, preparation, discardTimer;
  let frame = '', error = '', viewingLast = false, starting = false;
  // Telegram Desktop on Windows exposes document PiP but closes it
  // immediately, consuming the click. Use the verified video path first.
  // Keep document PiP as a retry option, or if video is unavailable.
  let preferVideo = desktop, retry = false, attempt = 0;
  const colors = {up:'#62ebac', down:'#ff746a', wait:'#f2c57f', muted:'#c3bdb4'};
  const docOK = () => window.isSecureContext && (!window.top || window.top === window) &&
    typeof window.documentPictureInPicture?.requestWindow === 'function';
  const standard = () => document.pictureInPictureEnabled &&
    typeof window.HTMLVideoElement?.prototype.requestPictureInPicture === 'function';
  const webkit = () => typeof window.HTMLVideoElement?.prototype.webkitSetPresentationMode === 'function';
  const videoOK = () => (standard() || webkit()) &&
    typeof window.HTMLCanvasElement?.prototype.captureStream === 'function';
  const inVideo = () => !!video && (document.pictureInPictureElement === video ||
    video.webkitPresentationMode === 'picture-in-picture');
  const inDocument = () => !!(win && card && !win.closed);
  const active = () => !starting && (inDocument() || inVideo());
  const busy = () => starting;
  const unavailable = 'Telegram on this device doesn’t allow a floating window. Use banners over other apps, or pin the signal inside Telegram.';

  function options() {
    const supported = !!(docOK() || videoOK());
    const help = active() ? win ?
      'The floating window is open. Tap Last call there to see it again.' :
      'Keep this Mini App open. When there’s no live call, the previous one is labeled Past.' :
      error || (supported ? 'Show the signal and your confirmed win rate above other apps. Keep this Mini App open.' : unavailable);
    return {supported, help, active:active(), starting, retry};
  }

  function node(doc, name, text, cls) {
    const el = doc.createElement(name);
    el.textContent = text;
    el.className = cls || '';
    return el;
  }

  function paint(info) {
    if (!canvas || !video) return;
    const previous = info.last && !info.last.active ?
      'Past: ' + info.last.side + '  ·  ' + info.last.time.slice(0,8) : '';
    const key = [info.side, info.time, info.tone, previous, info.mode,
      info.score?.wins, info.score?.losses, info.score?.rate].join('/');
    if (frame === key) return;
    frame = key;
    const pen = canvas.getContext('2d');
    pen.fillStyle = '#000000';
    pen.fillRect(0, 0, 720, 360);
    const accent = colors[info.tone];
    // The WebView2 origin strip covers the top ~36 CSS pixels in a
    // default-size window. Keep all information clear of that strip.
    const top = desktop ? 113 : 68;
    pen.fillStyle = '#eabb73';
    pen.fillRect(0, 0, 720, 4);
    pen.fillStyle = '#ffe6bc';
    pen.font = '650 32px Inter, "Segoe UI", sans-serif';
    pen.fillText('EUR/USD OTC  ·  5s', 36, top, info.score ? 260 : 530);
    if (info.score) {
      pen.font = '720 28px Inter, "Segoe UI", sans-serif';
      pen.fillStyle = colors.up;
      pen.fillText('W ' + info.score.wins, 318, top, 122);
      pen.fillStyle = colors.down;
      pen.fillText('L ' + info.score.losses, 456, top, 122);
    }
    pen.fillStyle = '#d2c2aa';
    pen.font = '700 26px Inter, "Segoe UI", sans-serif';
    pen.fillText(info.mode === 'real' ? 'REAL' : 'DEMO', 600, top, 88);
    pen.fillStyle = accent;
    pen.shadowColor = accent + '65';
    pen.shadowBlur = 27;
    pen.font = '850 100px Inter, "Segoe UI", sans-serif';
    pen.fillText(info.side, 30, desktop ? 216 : previous ? 178 : 202, 657);
    pen.shadowBlur = 0;
    pen.fillStyle = '#fff3dc';
    pen.font = '600 36px Inter, "Segoe UI", sans-serif';
    pen.fillText(info.time, 36, desktop ? 270 : 254, 652);
    if (info.score) {
      // Keep my confirmed win rate at lower left, even in video-only Telegram
      // clients. "—" means no personal decisions, not a 0% result.
      pen.fillStyle = '#ffdb91';
      pen.font = '720 33px Inter, "Segoe UI", sans-serif';
      pen.fillText('My rate ' + info.score.rate, 36, 328, 235);
    }
    if (previous) {
      pen.fillStyle = '#cec3b3';
      pen.font = '500 29px Inter, "Segoe UI", sans-serif';
      pen.fillText(previous, 290, 328, 394);
    }
    stream?.getVideoTracks?.()[0]?.requestFrame?.();
  }

  function standby() {
    // Never flash a default Demo label or replay an old direction on open.
    paint({side:'Connecting', tone:'wait', time:'Waiting for fresh data', mode:latest?.mode,score:latest?.score});
  }

  function render(data) {
    const modeChanged = latest?.mode !== data.mode;
    if (data.id && latest?.id !== data.id) viewingLast = false;
    latest = data;
    if (inDocument()) {
      const info = viewingLast && data.last ? data.last : data;
      win.document.body.dataset.tone = info.tone;
      const put = (el, value) => { if (el.textContent !== value) el.textContent = value; };
      const mode = data.mode === 'real' ? 'Real' : 'Demo';
      put(card.title, info === data ? 'EUR/USD OTC · 5s · ' + mode :
        (info.active ? 'Current call' : 'Past call · not live'));
      put(card.side, info.side);
      put(card.time, info.time);
      card.score.hidden = !data.score;
      if (data.score) {
        put(card.wins, 'W ' + data.score.wins);
        put(card.losses, 'L ' + data.score.losses);
        put(card.rate, 'My rate ' + data.score.rate);
      }
      card.recall.hidden = !data.last;
      put(card.recall, viewingLast ? 'Back to live' : 'Last call');
    }
    if (inVideo()) paint(data);
    else if (video && modeChanged) standby();
  }

  function cleanupVideo() {
    clearTimeout(discardTimer);
    const old = video, tracks = stream?.getTracks() || [];
    stream = video = canvas = preparation = null;
    frame = '';
    tracks.forEach(track => track.stop());
    if (old) {
      old.pause();
      old.srcObject = null;
      old.remove();
    }
  }

  function bounded(work, ms = 3200) {
    let timer;
    const timeout = new Promise((_, reject) => {
      timer = setTimeout(() => reject(Error('PiP timed out')), ms);
    });
    return Promise.race([work, timeout]).finally(() => clearTimeout(timer));
  }

  async function confirm(id, isOpen) {
    if (id !== attempt || !starting) throw Error('Cancelled');
    // Some webviews resolve the native request, then immediately discard
    // the surface. Draw while opening, but do not light the badge until
    // the window/element has survived the handoff.
    if (latest) render(latest);
    await new Promise(resolve => setTimeout(resolve, 360));
    if (id !== attempt || !starting || !isOpen()) throw Error('PiP did not stay open');
  }

  async function openDoc(id) {
    const popup = await window.documentPictureInPicture.requestWindow({width: 318, height: 158});
    if (!popup || popup.closed || id !== attempt || !starting || !popup.document?.body) {
      popup?.close();
      throw Error('Window unavailable');
    }
    win = popup;
    const timer = popup.setInterval(tick, 140);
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
      time:node(doc,'span','', 'timer'), recall:node(doc,'button','Last call'),
      score:node(doc,'div','','pipScore'), wins:node(doc,'b','','win'),
      losses:node(doc,'b','','loss'), rate:node(doc,'b','','personalRate')};
    const header = node(doc,'div','','pair');
    header.append(card.title, card.recall);
    card.score.append(card.rate,card.wins,card.losses);
    card.score.hidden = true;
    doc.body.append(header, card.side, card.time, card.score);
    card.recall.onclick = () => {
      viewingLast = !viewingLast;
      tick();
      if (latest) render(latest);
    };
  }

  function prepare() {
    if (active() || video || !videoOK()) return;
    try {
      const player = document.createElement('video');
      video = player;
      player.muted = player.playsInline = player.autoplay = true;
      player.setAttribute('aria-hidden','true');
      player.className = 'floatSource';
      document.body.append(player);
      canvas = document.createElement('canvas');
      canvas.width = 720;
      canvas.height = 360;
      // Capture only the generated signal card. Preload a real frame on
      // pointer-down so the click's user activation is not spent on playback.
      stream = canvas.captureStream(8);
      player.srcObject = stream;
      standby();
      preparation = player.play().then(() => true, () => false);
      discardTimer = setTimeout(() => {
        if (player === video && !starting && !inVideo()) cleanupVideo();
      }, 6000);
    } catch { cleanupVideo(); }
  }

  async function openVideo(id) {
    prepare();
    const player = video;
    if (!player) throw Error('Video unavailable');
    clearTimeout(discardTimer);
    if (!(player.readyState >= 1) && !(await preparation)) throw Error('Playback unavailable');
    if (player !== video || id !== attempt) throw Error('Cancelled');
    const leave = () => {
      if (player !== video) return;
      cleanupVideo();
      change();
    };
    if (standard()) {
      player.addEventListener('leavepictureinpicture', leave, {once:true});
      await player.requestPictureInPicture();
    } else {
      if (player.webkitSupportsPresentationMode?.('picture-in-picture') === false)
        throw Error('Unsupported video');
      await new Promise((resolve, reject) => {
        let entered = false;
        const modeChanged = () => {
          if (player.webkitPresentationMode === 'picture-in-picture') {
            entered = true;
            resolve();
          } else if (entered) leave();
          else reject(Error('PiP declined'));
        };
        player.addEventListener('webkitpresentationmodechanged', modeChanged);
        player.webkitSetPresentationMode('picture-in-picture');
        if (player.webkitPresentationMode === 'picture-in-picture') modeChanged();
      });
    }
    if (player !== video || id !== attempt || !inVideo()) throw Error('PiP not confirmed');
    player.addEventListener('pause', () => {
      // Avoid freezing an old direction under native media controls.
      if (player === video && inVideo()) close();
    });
    frame = '';
  }

  function closeDoc() {
    const previous = win;
    win = card = null;
    if (previous && !previous.closed) previous.close();
  }

  async function close() {
    ++attempt;
    starting = false;
    closeDoc();
    const old = video;
    if (inVideo()) {
      try {
        if (document.pictureInPictureElement === old) await bounded(document.exitPictureInPicture(), 900);
        else old.webkitSetPresentationMode('inline');
      } catch {}
    }
    if (video === old) cleanupVideo();
    change();
  }

  async function toggle() {
    if (starting) return;
    if (active()) return close();
    starting = true;
    change();
    viewingLast = retry = false;
    error = '';
    let id = ++attempt;
    try {
      if (docOK() && !(preferVideo && videoOK())) {
        try {
          await bounded(openDoc(id));
          if (id !== attempt) return;
          await confirm(id, () => inDocument() &&
            win.document.visibilityState !== 'hidden' &&
            (!('window' in window.documentPictureInPicture) ||
              window.documentPictureInPicture.window === win));
          cleanupVideo();
          return;
        } catch {
          if (id !== attempt) return;
          id = ++attempt; // reject late resolutions of a blocked native window
          closeDoc();
          preferVideo = !!videoOK();
          if (preferVideo && window.navigator?.userActivation?.isActive === false) {
            retry = true;
            error = 'Telegram needs another tap to try video picture-in-picture.';
            return;
          }
        }
      }
      if (!videoOK()) throw Error('Unavailable');
      await bounded(openVideo(id));
      await confirm(id, inVideo);
      preferVideo = true;
    } catch {
      if (id !== attempt) return;
      closeDoc();
      cleanupVideo();
      retry = true;
      preferVideo = false;
      error = 'Telegram couldn’t keep a floating window open. Try again or use Telegram banners when switching apps.';
    } finally {
      if (id === attempt) {
        starting = false;
        change();
      }
    }
  }

  return {active, busy, options, render, prepare, toggle, close};
}
