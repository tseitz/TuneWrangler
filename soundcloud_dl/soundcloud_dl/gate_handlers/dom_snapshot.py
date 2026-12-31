"""Shared DOM snapshot for the gate tools.

judgment.py picks an element by key and re-finds it by key at click time; inspect_gate.py
diffs two snapshots by key. Both must derive keys identically, or they name different
elements the same thing, so the derivation lives here once.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from playwright.async_api import Page

# Keys must survive a DOM insertion. A positional key (tag + querySelectorAll index)
# re-points at a different element the moment a node is added ahead of it, so the click
# lands somewhere other than what was chosen and nothing in the log says so. Content-derived
# instead: two identical elements collide and first-match wins, which is a far better
# failure than an arbitrary re-point.
#
# isVisible: Hypeddit's carousel keeps every slide in the DOM at once (marked
# 'upcomming-slide' — their real, misspelled class name) with a CSS transform that still
# passes offsetParent and display checks. Without excluding it, elements on a not-yet-active
# slide look clickable but silently do nothing.
_HELPERS_JS = """
// A gate repeats a data-step: hypeddit prints one "follow" button per artist, the track's
// and the remixer's. Keyed on the step alone the two collide, the snapshot offers only the
// first, and the second can never be chosen or clicked — so the gate refuses to unlock and
// the run reports whatever it was stuck on instead. data-url is what actually differs
// (the profile or track being acted on) and, unlike the label, does not change when the
// button flips to done.
const hash = (s) => {
  let h = 5381;
  for (let i = 0; i < s.length; i += 1) {
    h = ((h * 33) ^ s.charCodeAt(i)) >>> 0;
  }
  return h.toString(36);
};
// The hash is what makes the key unique — it covers the whole attribute, so two buttons
// whose URLs end the same way (/users/1/follow and /users/2/follow) still differ. The
// readable half is for the log only, so it is truncated and stripped: a key is page-supplied
// text that ends up in a log line, a CSS selector and a prompt.
const stepSuffix = (el) => {
  const sub = el.getAttribute('data-url') || el.getAttribute('data-title') || '';
  if (!sub) return '';
  const clean = sub.split('?')[0].split('#')[0].replace(/\\/+$/, '');
  const tail = clean
    .slice(clean.lastIndexOf('/') + 1)
    .replace(/[^A-Za-z0-9._-]/g, '')
    .slice(0, 24);
  return ':' + tail + '@' + hash(sub);
};
// An accordion header and the real action inside its panel share their text (backstaged's
// "Follow on Instagram"). Presence only, never the value: the header flips true/false as it
// opens, and a key that changed with it would read as the element vanishing.
const elKey = (el) => {
  if (el.id) return el.id;
  const step = el.getAttribute('data-step');
  if (step) return 'data-step=' + step + stepSuffix(el);
  const parts = [
    el.tagName.toLowerCase() + (el.hasAttribute('aria-expanded') ? '[disclosure]' : ''),
    el.getAttribute('href') || '',
    el.getAttribute('name') || '',
    (el.innerText || el.value || '').trim().slice(0, 40),
  ].join('|');
  return el.tagName.toLowerCase() + '@' + hash(parts);
};
// Opacity is not inherited, so an element in a transparent overlay reports 1 itself.
// InfluencePlanner keeps its step panel over the artwork at opacity 0 until Download is
// pressed; offering what is inside it had the model clicking a control nobody can see.
const isFaded = (el) => {
  for (let e = el; e !== null; e = e.parentElement) {
    if (getComputedStyle(e).opacity === '0') return true;
  }
  return false;
};
const isVisible = (el) => (
  el.offsetParent !== null
  && getComputedStyle(el).display !== 'none'
  && el.closest('.upcomming-slide') === null
  && !isFaded(el)
);
const TOGGLE_SEL = 'input[type="checkbox"], input[type="radio"]';
// A styled checkbox hides the real input (droploud: display:none, 0x0) and paints a span
// inside the wrapping label. The input therefore fails isVisible and is never offered, so
// the label is the only thing that can be clicked — and clicking it toggles the input
// natively, with a trusted event.
const toggleOf = (el) => (
  el.matches(TOGGLE_SEL) ? el : el.querySelector(TOGGLE_SEL)
);
// Site furniture, never the gate. Recorded rather than dropped so a gate that does put a
// control in its own header is still reachable through judgment.py's fallback.
// The classes are pumpyoursound's: the channel's profile links above its gate, and the ads below.
const CHROME_SEL = 'nav, [role="navigation"], [role="contentinfo"], [role="banner"],'
  + ' .profileInfo .topBox, .fangate-b0n0r0s, .moreFreeTrack';
// A header or footer is site furniture only at page level, as in HTML's own landmark
// rules. pl8list's dialog keeps its continue button in the dialog's <footer>.
const SECTION_SEL = 'article, section, aside, main, dialog, [role="dialog"],'
  + ' [role="alertdialog"]';
// Fine print sits inside the gate card. Gaterush's Terms link, clicked while a step
// verified, left the page and threw away every step already done.
const LEGAL_RE = /^(terms( of (service|use))?|privacy( policy)?|dmca|cookies?( policy)?|imprint)$/i;
// The gate site advertising its own socials. Droploud's "Follow us on Instagram
// @droploud.official" card sits beside the gate, and the model kept picking its Follow
// button over the gate's own "I did it". Kept narrow: only the site's own handle counts, so
// the artist's links stay offered. SoundCloud and Spotify are left out because a gate may
// genuinely ask for those.
const PROMO_HOSTS = ['instagram.com', 'twitter.com', 'x.com', 'tiktok.com', 'facebook.com',
  'youtube.com'];
const brandLabel = () => {
  const parts = location.hostname.toLowerCase().replace(/^www\\./, '').split('.');
  if (parts.length < 2) return '';
  let label = parts[parts.length - 2];
  if (label.length <= 3 && parts.length >= 3) label = parts[parts.length - 3];
  return label.length >= 4 ? label : '';
};
const isOwnPromo = (el) => {
  const brand = brandLabel();
  if (!brand) return false;
  const href = el.getAttribute('href');
  if (href) {
    try {
      const u = new URL(href, location.href);
      const host = u.hostname.toLowerCase().replace(/^www\\./, '');
      const social = PROMO_HOSTS.some((d) => host === d || host.endsWith('.' + d));
      if (social && u.pathname.toLowerCase().replace(/[^a-z0-9]/g, '').includes(brand)) {
        return true;
      }
    } catch (e) { /* an unparsable href is not a social link */ }
  }
  let e = el.parentElement;
  for (let depth = 0; e !== null && depth < 6; depth += 1, e = e.parentElement) {
    // A promo card is tight: climbing into a container that also holds the gate would
    // brand the gate's own buttons with the card next to them.
    const text = e.innerText || '';
    if (text.length > 300 || e.querySelectorAll('__SELECTOR__').length > 3) return false;
    if (text.toLowerCase().includes('@' + brand) && /\\bfollow us\\b/i.test(text)) return true;
  }
  return false;
};
const isChrome = (el) => {
  if (el.closest(CHROME_SEL) !== null) return true;
  if (isOwnPromo(el)) return true;
  if (el.tagName === 'A' && LEGAL_RE.test((el.innerText || '').trim())) return true;
  const band = el.closest('header, footer');
  return band !== null && band.closest(SECTION_SEL) === null;
};
// A gate is a small card; the page around it can run for thousands of pixels. Droploud's
// FAQ accordions are interactive, far below the fold, and every expand counts as the page
// changing — enough to keep the stuck-detector quiet while a run burns all its turns.
const ON_SCREEN_MARGIN = 150;
const onScreen = (el) => {
  const r = el.getBoundingClientRect();
  if (r.width === 0 && r.height === 0) return false;
  const m = ON_SCREEN_MARGIN;
  return r.bottom > -m && r.top < window.innerHeight + m
    && r.right > -m && r.left < window.innerWidth + m;
};
// Something else is on top of it, so a click would land there instead — pl8list's dialog
// over its own comment box. Centre point only, and a centre off the viewport is unknown,
// not covered: onScreen already decides those.
const isCovered = (el) => {
  const r = el.getBoundingClientRect();
  const x = r.left + r.width / 2;
  const y = r.top + r.height / 2;
  if (x < 0 || y < 0 || x >= window.innerWidth || y >= window.innerHeight) return false;
  const hit = document.elementFromPoint(x, y);
  return hit !== null && !el.contains(hit) && !hit.contains(el);
};
"""

# div.socBtn: pumpyoursound's "SoundCloud Follow", the step its gate waits on, is a bare div. It
# loses data-href once done, and pressing it again does nothing.
_SELECTOR = "a, button, input, textarea, form, label, div.socBtn[data-href]"


def _js(body: str) -> str:
    return body.replace("__HELPERS__", _HELPERS_JS).replace("__SELECTOR__", _SELECTOR)


SNAPSHOT_JS = _js("""
() => {
  __HELPERS__
  return Array.from(document.querySelectorAll('__SELECTOR__')).map((el) => {
    const toggle = toggleOf(el);
    // Only a label that wraps a checkbox or radio is a control. Every other label is
    // caption text for a field already offered in its own right.
    if (el.tagName === 'LABEL' && toggle === null) return null;
    return {
      key: elKey(el),
      id: el.id || '',
      step: el.getAttribute('data-step') || '',
      tag: el.tagName.toLowerCase(),
      // An SVG <a> matches the 'a' selector but its className is an SVGAnimatedString, not
      // a string. Every reader here calls .lower().split() on it.
      // Variant-prefixed utility classes are dropped: Tailwind's `disabled:opacity-50` sits on
      // every shadcn button, enabled or not, and the model read it as the control being
      // disabled (backstaged's enabled "Unlock for free" was never picked). A real state
      // class has no colon, and every reader here matches whole tokens.
      cls: (typeof el.className === 'string' ? el.className : (el.getAttribute('class') || ''))
        .split(/\\s+/).filter((c) => c && !c.includes(':')).join(' '),
      href: el.getAttribute('href') || '',
      type: ((toggle || el).getAttribute('type') || '').toLowerCase(),
      // Without this a tick is invisible to the snapshot diff, so _did_it_move reports
      // changed=False and the only control that opens the gate is banned as dead.
      checked: toggle !== null && toggle.checked === true,
      disabled: el.disabled === true || el.hasAttribute('disabled')
        || el.getAttribute('aria-disabled') === 'true',
      visible: isVisible(el),
      // A section header that shows or hides a step. Collapsing one never advances a gate.
      disclosure: el.hasAttribute('aria-expanded'),
      expanded: el.getAttribute('aria-expanded') === 'true',
      chrome: isChrome(el),
      onscreen: onScreen(el),
      covered: isCovered(el),
      text: (el.innerText || el.value || '').trim().slice(0, 60),
      placeholder: el.getAttribute('placeholder') || '',
      name: el.getAttribute('name') || '',
      // ToneDen's download button says "FREE DOWNLOAD" and carries the same classes whether
      // the gate is locked or open — only the icon changes, padlock to arrow. Without this
      // the two states are indistinguishable to every reader here and to the model.
      //
      // Capped both ways, like text and stepSuffix above: this is page-supplied and every
      // record is sent verbatim to the model on all 25 turns, so an element wrapping a few
      // thousand long data-icon values would cost real tokens on each one.
      icons: Array.from(new Set([
        ...Array.from(el.querySelectorAll('[data-icon]'))
          .map((i) => (i.getAttribute('data-icon') || '').toLowerCase()),
        // InfluencePlanner uses the same padlock/arrow idiom and spells it nowhere near
        // data-icon: class="lucide lucide-lock" on the <svg> itself.
        ...Array.from(el.querySelectorAll('svg[class*="lucide-"]'))
          .flatMap((i) => (i.getAttribute('class') || '').toLowerCase().split(' '))
          .filter((c) => c.startsWith('lucide-'))
          .map((c) => c.slice(7)),
      ].map((s) => s.slice(0, 32)).filter(Boolean))).slice(0, 8),
    };
  }).filter((rec) => rec !== null);
}
""")

# Prefers a visible match: a colliding key on a hidden carousel slide must not win over
# the on-screen element the snapshot actually offered to the model.
FIND_BY_KEY_JS = _js("""
(key) => {
  __HELPERS__
  const matches = Array.from(document.querySelectorAll('__SELECTOR__'))
    .filter((el) => elKey(el) === key);
  if (matches.length === 0) return null;
  return matches.find(isVisible) || matches[0];
}
""")


async def snapshot_elements(page: Page) -> list[dict[str, Any]]:
    """Return one record per interactive element on the page, in document order."""
    return await page.evaluate(SNAPSHOT_JS)


async def find_element_by_key(page: Page, key: str) -> Any | None:  # noqa: ANN401
    """Re-locate the element a snapshot key pointed at, or None."""
    handle = await page.evaluate_handle(FIND_BY_KEY_JS, key)
    return handle.as_element()


# What the gate is visibly still working on, or null. Short text only: a paragraph that
# happens to end in "..." is copy, not a status.
BUSY_JS = _js("""
() => {
  __HELPERS__
  const STATUS = /\\b\\w+ing\\s*(\\.{3}|…)$/i;
  // Not role="progressbar": gaterush's step indicator is one, and is always on screen.
  const SPIN = '[aria-busy="true"], .animate-spin, [class*="spinner"], #preloader';
  for (const el of document.querySelectorAll(SPIN)) {
    if (isVisible(el) && onScreen(el)) return 'spinner';
  }
  for (const el of document.querySelectorAll('button, p, span, div, h1, h2, h3, h4, h5, h6')) {
    if (el.children.length > 2) continue;
    const text = (el.innerText || '').trim();
    if (text.length > 0 && text.length <= 40 && STATUS.test(text)
        && isVisible(el) && onScreen(el)) return text;
  }
  return null;
}
""")


async def page_busy(page: Page) -> str | None:
    """What the page shows it is still working on ("UNLOCKING...", a spinner), or None."""
    return await page.evaluate(BUSY_JS)
