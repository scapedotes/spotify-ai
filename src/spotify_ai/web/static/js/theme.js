/* =========================================================================
   B-7 · the theme toggle's memory.
   =========================================================================
   The toggle itself is a plain GET form in base.html: the server reads
   `?theme=` and renders the other palette, so the control works with
   scripting disabled.  What a form cannot do is remember the answer for the
   *next* page, and that is the whole of this file: when the address the
   browser just landed on names an explicit theme, store it in the
   `spotify_theme` cookie that base.html reads on the server for every later
   render.  Storing it server-rendered (rather than switched by a script
   after paint) is what keeps the first paint free of a flash.

   Contract with base.html:
     * the query parameter is the only trigger - a page that was rendered from
       the stored choice has nothing new to remember, so this does not fight
       the precedence rules in the template;
     * `?theme=auto` means "forget my choice" and clears the cookie, so the
       unchosen case (prefers-color-scheme, resolved in design-tokens.css)
       can be reached again;
     * anything else is ignored: the server refuses unknown names, and so does
       this file, so a hand-typed value cannot pin the cookie to a theme that
       does not exist.
   ========================================================================= */
(function () {
  'use strict';

  var COOKIE = 'spotify_theme';
  var THEMES = ['dark', 'light'];
  var ONE_YEAR_SECONDS = 60 * 60 * 24 * 365;

  function readRequestedTheme() {
    if (typeof URLSearchParams !== 'function') return null;
    try {
      return new URLSearchParams(window.location.search).get('theme');
    } catch (error) {
      return null; /* an unusable query string is not worth a console error */
    }
  }

  function writeCookie(value, maxAgeSeconds) {
    var parts = [
      COOKIE + '=' + encodeURIComponent(value),
      'path=/',
      'max-age=' + String(maxAgeSeconds),
      'samesite=lax',
    ];
    if (window.location.protocol === 'https:') parts.push('secure');
    document.cookie = parts.join('; ');
  }

  function clearCookie() {
    writeCookie('', 0);
  }

  var requested = readRequestedTheme();
  if (requested === null) return; /* no explicit choice on this page */
  if (requested === 'auto') {
    clearCookie();
    return;
  }
  if (THEMES.indexOf(requested) === -1) return; /* unknown name: ignored */
  writeCookie(requested, ONE_YEAR_SECONDS);
})();
