# Eepy Host — UI Transition Animation Standard (PINNED v1)

Status: **pinned for Max's review.** Phase 1 = this standard + the reference
implementation in `mock/index.html`. The platform-wide apply to the Next.js
frontend is a later round, after Max locks the standard.

The bar (Max): animations must be *fast, clean, unobtrusive* — they may never
compete with content ("obscure from the function and form of the website").
Every rule below serves that bar.

Scope note: this standard governs **state-change transitions** (view
enter/exit, hover, press, reveals, loading). The product's pre-existing **idle
decorations** (the CozyBackdrop starfield twinkle, `steps()`-based) are a
separate, already-shipped behavior; they stay as-is, are opacity-only, and are
frozen by `prefers-reduced-motion` like everything else.

---

## 1. Duration scale

| Use | Duration |
|---|---|
| Hover / press feedback | **120 ms** |
| State reveal (expand, result line, list fill) | **200 ms** |
| View exit | **240 ms** |
| View enter | **300 ms** |
| Loading skeleton cycle | **~1.2 s** (opacity pulse, see §4) |

Nothing slower than 300 ms enters a state change; nothing faster than 120 ms.
The whole scale lives in four CSS custom properties so the Next.js apply is a
token paste, not a search-and-replace.

## 2. Easing — one curve, named

```css
--ease-cozy: cubic-bezier(0.2, 0, 0.2, 1);
```

Named **cozy**: fast-out, slow-in.

- **One** easing for every state-change transition. No per-element variants.
- Monotonic — **zero overshoot by construction**: nothing springs, bounces, or
  wobbles.
- Replaces the product's current `steps(2)` hover/press easing on apply.

## 3. Animated properties

- **`transform` and `opacity` only.** Never layout properties
  (`width` / `height` / `top` / `left` / `margin` / `padding` / `font-size` /
  `line-height` / `box-shadow` / `filter` on interactive elements).
- Lift, press, and slide are all `transform`; fades are `opacity`.
- **Container resizes are instant.** When a region grows (stats block, result
  line), the height changes in one frame and the *content* reveals with
  opacity + slide — layout is never the thing that moves.
- Non-motion state changes (border tint on hover, brightness, focus ring) snap
  instantly — they are state, not animation, and cost nothing.

## 4. Patterns

| Pattern | Definition |
|---|---|
| **View enter** | `opacity 0→1` + `translateY(+10px)→0`, 300 ms, cozy |
| **View exit** | `opacity 1→0` + `translateY(0→−10px)`, 240 ms, cozy |
| **Card hover** | `translateY(−1px)` lift, 120 ms, cozy (1 px — restrained; supersedes the current 3 px `steps()` `.lift`) |
| **Press** | `scale(0.98)`, 120 ms, cozy (a press replaces a hover lift — never stacks) |
| **Loading skeleton** | opacity pulse `1 → 0.45 → 1`, ~1.2 s cycle, cozy; skeleton blocks are **content-sized** (one row per real row) so resolving never shifts layout |
| **Grid stagger** | 24 ms/item, **capped at 240 ms** total delay — a long grid never adds more than 0.24 s |
| **State reveal** | `opacity 0→1` + `translateY(+6px)→0`, 200 ms, cozy |

View slide distance is pinned to the **8–12 px** band; the reference uses 10 px.

## 5. Restraint rules

1. **One animated focal layer per view.** Dashboard grid → the card grid is
   the focal layer. Detail view → the content panels + tool list. The
   sidebar, page header, starfield, and chrome never participate in
   state-change animation.
2. **No bounce, no overshoot, no infinite attention loops on content.**
3. **`prefers-reduced-motion: reduce` → no animation at all.** Transitions and
   animations off; every state appears instantly. The reduced path must be a
   pure display-state swap (the mock gates all motion behind one class, so
   reduced motion is a two-line change).
4. **Transitions never block input.** Hover/press respond within 120 ms; a
   view swap starts on click, not after a timeout; skeleton timers never gate
   pointer events.
5. **Content wins.** If an animation and a data change can't both be visible
   at once, the data change wins instantly.

## 6. Zero-deps port to the Next.js frontend (later round)

No library, no new package, no JS framework feature required:

- **Tokens** → `:root` in `frontend/app/globals.css`:
  `--ease-cozy`, `--dur-hover:120ms`, `--dur-reveal:200ms`, `--dur-view-out:240ms`,
  `--dur-view-in:300ms`, `--slide-view:10px`, `--stagger:24ms`, `--stagger-cap:240ms`.
- **Component classes** → in `globals.css`, re-point the existing
  `.lift` (3 px `steps(2)` → 1 px `transform`, 120 ms cozy) and add a
  `.pressable` (`:active { transform: scale(0.98) }`, 120 ms cozy). Class
  names stay, so most call sites need no JSX change; `steps()` hover/press
  lines in `.btn` / `.btn-icon` transitions are replaced by the tokens.
- **View transitions** → each dashboard route is already a client component
  that mounts/unmounts on navigation. Apply the mock's two-line pattern
  (add `.leaving`, `setTimeout(exit ms)` → swap, reflow, add `.in`) in a tiny
  shared hook (`useViewTransition`), or adopt the App Router's native
  `startViewTransition()` for the crossfade — durations/easing from the tokens
  still apply. Either way it is ~20 lines of CSS + one hook.
- **Stagger** → inline `transition-delay: min(i*24, 240)ms` per grid item
  (the mock's `staggerIn()` is 15 lines of vanilla JS, port verbatim).
- **Skeleton** → the `.skel` opacity keyframes; content-sized blocks per
  pattern §4.
- **Reduced motion** → the one `@media (prefers-reduced-motion: reduce)`
  block from the mock, at the bottom of `globals.css`.
- **Nothing else changes**: no Framer Motion, no CSS-in-JS runtime, no CDN,
  no keyframe library.

## 7. Reference implementation

`mock/index.html` — standalone, zero-deps (inline CSS + vanilla JS, real
palette/typography/component classes from `DESIGN.md`, `tailwind.config.js`
and `app/globals.css`):

- **Three views**: My MCP Servers grid (HappyFox / Portainer ×2 / Spotify) →
  template detail + tool list (HappyFox, 24 real seed tools) → back.
- **All standard patterns implemented**: staggered load-in, 1 px card hover,
  0.98 press, 240/300 ms view transitions, 1.2 s content-sized skeleton beat,
  state reveals (30-day stats expand, live-test result line), 24 ms capped
  grid stagger, reduced-motion kill switch.
- **`?demo=1`** — deterministic choreographed tour on fixed code timing (no
  input, no display feedback), starts ~1 s after page load, runs ~18.5 s:
  staggered load-in → card hover → press → detail transition → skeleton beat
  → tool-list stagger → back transition → second-card hover → stats reveal →
  hosted-card hover → live-test press/result. Manual hover/click behavior is
  identical to the demo states (the demo only adds `.is-hover` / `.is-press`
  classes that mirror `:hover` / `:active`).
