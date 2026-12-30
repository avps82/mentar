/* Countdown and "still here" signal for a practice test. The server owns the clock: this
 * only shows it, saves the current answer when it runs out, and works without any of it. */
(function () {
  // Dictation on a computer with no speech engine: the browser's own LOCAL voice reads the
  // words, asked for only when the button is pressed.
  var sayButton = document.getElementById("naplan-say");
  if (sayButton && sayButton.dataset.words) {
    var synth = window.speechSynthesis;
    if (synth) synth.getVoices();
    var localVoice = function () {
      return synth.getVoices().filter(function (v) {
        return v.localService && /^en/i.test(v.lang);
      })[0];
    };
    // Chrome lists its voices a moment after the page loads: a quick click must wait for
    // them rather than do nothing.
    var withVoice = function (then) {
      if (localVoice()) { then(localVoice()); return; }
      var done = false;
      var finish = function () {
        if (done) return;
        done = true;
        synth.removeEventListener("voiceschanged", finish);
        if (localVoice()) then(localVoice());
      };
      synth.addEventListener("voiceschanged", finish);
      setTimeout(finish, 3000);
    };
    sayButton.addEventListener("click", function () {
      fetch(sayButton.dataset.words, {method: "POST"})
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (d) {
          if (!d || !synth) return;
          // never a network voice; the message on the page says what to do
          withVoice(function (voice) {
            var u = new SpeechSynthesisUtterance(d.say);
            u.voice = voice; u.lang = voice.lang; u.rate = 0.85;
            synth.cancel();
            synth.speak(u);
          });
        });
    });
  }

  // Writing is saved as the child types, so a closed window loses at most a few seconds.
  var writing = document.getElementById("naplan-writing");
  if (writing) {
    var sent = writing.value, note = document.getElementById("naplan-saved"), busy = false;
    setInterval(function () {
      // one save at a time: a slow one must not land after, and over, a newer one
      if (busy || writing.value === sent) return;
      var value = writing.value;
      busy = true;
      fetch(writing.form.action, {method: "POST", body: new URLSearchParams(new FormData(writing.form))})
        .then(function (r) {
          // a safety freeze answers with its own page: go there
          if (r.redirected && /\/frozen$/.test(r.url)) { window.location.href = r.url; return; }
          if (r.ok) { sent = value; note.textContent = "Saved."; }
          else note.textContent = "Not saved yet: will try again.";
        })
        .catch(function () { note.textContent = "Not saved yet: will try again."; })
        .then(function () { busy = false; });
    }, 10000);
    // Leaving the page another way (a link, closing the tab): send what is not saved yet.
    writing.form.addEventListener("submit", function () { sent = writing.value; });
    window.addEventListener("pagehide", function () {
      if (writing.value !== sent && navigator.sendBeacon) {
        navigator.sendBeacon(writing.form.action, new URLSearchParams(new FormData(writing.form)));
      }
    });
  }

  var box = document.getElementById("naplan-timer");
  if (!box) return;
  var left = parseInt(box.dataset.left, 10);
  var clock = document.getElementById("naplan-clock");
  var say = document.getElementById("naplan-announce");
  var form = document.getElementById("naplan-form");
  var toggle = document.getElementById("naplan-clock-toggle");

  toggle.hidden = false;
  toggle.addEventListener("click", function () {
    clock.hidden = !clock.hidden;
    toggle.textContent = clock.hidden ? "Show clock" : "Hide clock";
  });

  function show() {
    var s = left % 60;
    clock.textContent = Math.floor(left / 60) + ":" + (s < 10 ? "0" : "") + s;
  }

  if (left <= 0) {
    // the server allows a few seconds of grace before it ends the part
    setTimeout(function () { window.location.reload(); }, 4000);
    return;
  }
  var timer = setInterval(function () {
    left -= 1;
    show();
    if (left === 600 || left === 300 || left === 60) say.textContent = left / 60 + " minutes left";
    if (left <= 0) {
      clearInterval(timer);
      // send what is on screen now, while it still counts
      if (form && form.elements.uid) form.submit();
      else window.location.reload();
    }
  }, 1000);

  function beat() {
    fetch(box.dataset.beat, {method: "POST"})
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) { if (d && typeof d.seconds_left === "number") left = d.seconds_left; })
      .catch(function () { /* offline for a moment: the next one will do */ });
  }
  beat();
  setInterval(beat, 20000);
})();
