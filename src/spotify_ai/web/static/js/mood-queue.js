/* S5 · mood-queue chips on Discover.
 *
 * The rail is honest by construction: every chip starts disabled with the
 * tooltip "Connect Spotify to queue a mood".  Only a 2xx from
 * GET /api/spotify/player/state enables them.  Nothing here fabricates a queue,
 * a track or a success: a non-2xx leaves the chips disabled and says queueing
 * is unavailable; a press reports the player's own answer (or its failure).
 */
(function () {
  "use strict";

  var STATE_URL = "/api/spotify/player/state";
  var COMMAND_URL = "/api/spotify/player/command";
  var PLAN_URL = "/discover/mood-queue/";

  function ready(fn) {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", fn, { once: true });
    } else {
      fn();
    }
  }

  ready(function () {
    var rail = document.querySelector("[data-testid='mood-queue-rail']");
    if (!rail) return;
    var chips = Array.prototype.slice.call(
      rail.querySelectorAll(".mood-queue-chip")
    );
    var status = rail.querySelector("[data-testid='mood-queue-status']");
    var toast = rail.querySelector("[data-testid='mood-queue-toast']");
    var toastTimer = null;

    function say(message, kind, showToast) {
      if (status) status.textContent = message;
      if (showToast === false || !toast) return;
      toast.textContent = message;
      toast.hidden = false;
      toast.classList.remove("toast-success", "toast-error", "toast-info");
      toast.classList.add("toast-" + (kind || "info"));
      if (toastTimer) clearTimeout(toastTimer);
      toastTimer = setTimeout(function () {
        toast.hidden = true;
      }, 5000);
    }

    function setEnabled(enabled) {
      chips.forEach(function (chip) {
        chip.disabled = !enabled;
        chip.title = enabled ? "Queue this mood" : "Connect Spotify to queue a mood";
      });
    }

    function queueTrack(uri) {
      // The player rail's own contract: one command, one URI, the device state
      // read back.  A queue append answers `agrees: null` because Spotify
      // reports nothing about the queue — that is not a failure.
      return fetch(COMMAND_URL, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "queue", uri: uri }),
      }).then(function (response) {
        if (!response.ok) {
          throw new Error("HTTP " + response.status);
        }
        return response.json().catch(function () {
          return {};
        });
      });
    }

    function planTracks(mood) {
      return fetch(PLAN_URL + encodeURIComponent(mood), {
        headers: { Accept: "application/json" },
      }).then(function (response) {
        if (!response.ok) throw new Error("HTTP " + response.status);
        return response.json();
      });
    }

    chips.forEach(function (chip) {
      chip.addEventListener("click", function () {
        var label = chip.getAttribute("data-label") || "that mood";
        var mood = chip.getAttribute("data-mood");
        setEnabled(false);
        say("Queueing " + label + "…", "info");
        planTracks(mood)
          .then(function (plan) {
            var tracks = Array.isArray(plan.tracks) ? plan.tracks : [];
            if (!tracks.length) {
              // The catalogue answered honestly: there is nothing to queue.
              throw new Error("no tracks matched");
            }
            return tracks
              .reduce(function (chain, track) {
                return chain.then(function () {
                  return queueTrack(track.uri);
                });
              }, Promise.resolve())
              .then(function () {
                return tracks.length;
              });
          })
          .then(function (queued) {
            say(
              "Queued " + queued + " track" + (queued === 1 ? "" : "s") +
                " for " + label + ".",
              "success"
            );
          })
          .catch(function (error) {
            var message = String(error && error.message ? error.message : "");
            if (/^HTTP \d+/.test(message)) {
              say("Could not queue " + label + " — playback is unavailable right now.", "error");
            } else if (message === "no tracks matched") {
              say("No matching tracks found for " + label + ".", "error");
            } else {
              say("Could not queue " + label + ".", "error");
            }
          })
          .then(function () {
            setEnabled(true);
          });
      });
    });

    fetch(STATE_URL, { headers: { Accept: "application/json" } })
      .then(function (response) {
        if (!response.ok) {
          throw new Error("HTTP " + response.status);
        }
        return response.json();
      })
      .then(function (payload) {
        if (payload && payload.available === false) {
          setEnabled(false);
          say(
            payload.detail ||
              payload.error ||
              "Spotify playback is temporarily unavailable.",
            "info",
            false
          );
          return;
        }
        setEnabled(true);
        say("Pick a mood to queue it.", "info", false);
      })
      .catch(function () {
        setEnabled(false);
        say("Connect Spotify to queue a mood.", "error", false);
      });
  });
})();
