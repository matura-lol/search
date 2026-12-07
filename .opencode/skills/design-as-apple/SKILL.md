---
name: design-as-apple
description: Apply Apple's Human Interface Guidelines UX principles (clear hierarchy, alignment and grouping, progressive disclosure, legible type, WCAG contrast, 44pt hit targets, press states, purposeful motion, modality with an obvious exit) to web or app interfaces. Use when asked to make an interface feel more Apple-like, to "design as Apple", to audit a UI against HIG, or to improve UX ergonomics. UX only — do NOT copy Apple's glossy/Liquid Glass visual treatment.
---

# Design as Apple (UX only)

Ground every change in Apple's Human Interface Guidelines:
<https://developer.apple.com/design/human-interface-guidelines>
(foundations: Layout, Typography, Color, Accessibility, Motion; components: Buttons, Menus;
patterns: Modality, Loading, Feedback).

This skill deliberately takes the **behaviour and ergonomics** and leaves the **gloss**:
no Liquid Glass, no translucent materials, no glossy gradients, no heavy blur/shadows.
Keep the host product's own visual identity.

## Core principles (what to apply)

1. **Visual hierarchy** — order by importance, top→bottom / leading→trailing; align items so
   the eye can scan; indent to show subordination.
2. **Grouping** — use whitespace, container shapes, or separators to show what belongs together
   and what doesn't.
3. **Progressive disclosure** — don't show everything at once; hide advanced/secondary UI behind
   a disclosure, menu, or scroll. Reduces cognitive load.
4. **Typography legibility** — body text ≈17pt (iOS) / 13pt (macOS); never below ~11–12px; avoid
   Light/Thin/Ultralight weights; prefer Regular→Bold; use **one** family; build hierarchy with
   weight + size + colour, not extra typefaces. Support text scaling (relative units).
5. **Contrast (WCAG AA)** — ≥ 4.5:1 for normal text (≤ ~17pt); ≥ 3:1 for ≥ 18pt or bold text and
   for meaningful icons/borders. Check both light and dark themes.
6. **Hit targets** — any button/control needs a ~44×44pt hit region, regardless of input method
   (fingertip, pointer, eyes, remote). Pad small icons; enforce on coarse pointers.
7. **Press states** — every custom control must visibly react to press; without one it feels
   broken.
8. **One prominent action** — at most 1–2 prominent (accent) buttons per view; distinguish the
   preferred option by **style, not size**.
9. **Purposeful, brief motion** — motion must carry meaning (status, feedback, spatial
   relationship), be brief/precise, never block input, and never run on frequent interactions
   just for decoration. Realistic direction (slide in from where it came).
10. **Motion is optional** — always honour `prefers-reduced-motion`; never make motion the only
    carrier of information.
11. **Modality done right** — use sheets/dialogs sparingly, for a focused task; always give an
    obvious, labelled exit (close button + Escape + backdrop); don't trap people.
12. **Feedback for states** — loading, empty, error, and success must be explicit; never leave a
    dead-looking screen.
13. **Don't rely on colour alone** — pair colour with text/shape/icon; support larger text.
14. **Adaptability** — layouts must survive different viewport sizes, orientations, and text
    sizes without breaking.

## Workflow

1. **Inventory** every interactive element (links, buttons, inputs, tabs, cards). For each,
   check hit area, hover, active/press, focus-visible, disabled.
2. **Type pass** — set a body size ≥16px, smallest meta text ≥12px, weights ≥400, single family,
   relative sizes (`rem`/`em`), line-height ~1.4–1.6.
3. **Contrast audit** — compute WCAG ratios for each text/icon token against its backgrounds in
   both themes; fix anything below 4.5 (small) / 3 (large or bold). Use a script, not eyeballing.
4. **Press + focus** — add `:active` feedback and a visible `:focus-visible` ring to every control.
5. **Hit areas** — pad icon-only controls to ≥44×44 on `@media (pointer: coarse)` (and ideally
   everywhere).
6. **Motion review** — durations ≤ ~300ms, ease-out, one property family; disable under
   `prefers-reduced-motion`; ensure nothing waits on an animation to become usable.
7. **Dialogs** — `role="dialog"`, `aria-modal="true"`, `aria-label`; Escape + backdrop close;
   move focus in on open, trap Tab, restore focus to the trigger on close.
8. **Disclosure** — collapse non-essential sections; remember the user's choice.
9. **Verify** — keyboard-only pass, 200% zoom, reduced-motion, coarse pointer, both themes.

## Anti-patterns (explicitly out of scope)

- Liquid Glass / frosted-glass material imitation, glossy highlights, specular gradients.
- Heavy drop shadows or blur used to fake "premium".
- Gratuitous or looping decorative animation on frequently used controls.
- Hiding required information behind hover only.
- Shrinking type below legibility to fit more in.
- Multiple competing accent/primary buttons in one view.

## Verifying contrast quickly

```python
def lum(hex):
    h = hex.lstrip("#"); rgb = [int(h[i:i+2], 16)/255 for i in (0, 2, 4)]
    rgb = [c/12.92 if c <= 0.03928 else ((c+0.055)/1.055)**2.4 for c in rgb]
    return 0.2126*rgb[0] + 0.7152*rgb[1] + 0.0722*rgb[2]
def ratio(a, b):
    la, lb = sorted((lum(a), lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)
# target: >= 4.5 for body text, >= 3 for large/bold text and meaningful icons
```

## Notes for matura.lol

- Visual identity is a flat, dark-first, DuckDuckGo-flavoured UI — keep it; do not add glass.
- Existing motion (bento hover particles, flame, glow) is decorative and hover-scoped; keep it
  reduced-motion-safe and off the frequent search path.
- Overlays already use `role=dialog`/`aria-modal`, Escape, and backdrop close — keep the pattern
  and add focus move/trap/restore.
- Hit-area fixes for icon controls belong under `@media (pointer: coarse)` so desktop density
  isn't sacrificed.
