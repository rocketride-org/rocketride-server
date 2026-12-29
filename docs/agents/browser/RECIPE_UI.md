# App UI: a mood, a theme, then finish

Design it for this one customer. RECIPE_SCREEN.md gives the shape.

## 1. Mood and color

create_app offers two looks: take one, unless the request names its own. Tie it to one real thing in the customer's world and write that at the top of App.tsx: `// Mood: brisk and salty. Color: orange kayak on dark sea`. The terms:

- **H**, the main hue: 25 red, 50 orange, 85 gold, 145 green, 195 teal, 235 blue, 270 indigo, 305 purple, 350 pink. **H2**, at least 60 away. With 50 or 85, accent and primary are c(0.7, 0.17) with dark text, or they turn brown.
- **Look:** `tint` a page softly tinted with H · `block` a full-width band of solid color holding the headline and main action · `dark` a deep H page with bright accents · `split` a tall solid panel beside the work, stacked on a phone.
- **Shape:** one radius: 4, 12 or 22px; things inside a panel get half. **Titles:** a serif, a heavy sans or a rounded sans.

Be bold: no pale page with a small title and white bordered cards.

## 2. Theme, once, on the root

```tsx
const H = 235, H2 = 50;
const c = (l: number, k: number, h = H) => `oklch(${l} ${k} ${h})`;
const theme = {
	'--rr-bg-default': c(0.965, 0.014), '--rr-bg-paper': c(0.995, 0.004), '--rr-bg-surface-alt': c(0.925, 0.025),
	'--rr-text-primary': c(0.25, 0.04), '--rr-text-secondary': c(0.45, 0.04),
	'--rr-border': c(0.86, 0.03), '--rr-bg-input': '#fff', '--rr-border-input': c(0.65, 0.04),
	'--rr-ui-primary-bg': c(0.47, 0.13), '--rr-ui-primary-fg': '#fff', '--rr-ui-radius': '12px', '--rr-ui-radius-sm': '8px', '--rr-ui-btn-h': '44px',
	'--accent': c(0.47, 0.13), '--accent-soft': c(0.92, 0.05), '--second': c(0.72, 0.16, H2), '--second-soft': c(0.93, 0.06, H2),
	colorScheme: 'light', flex: 1, minHeight: 0, overflowY: 'auto', background: 'var(--rr-bg-default)', color: 'var(--rr-text-primary)', fontSize: 15, lineHeight: 1.5,
} as React.CSSProperties;
```

- The root div is `AppLayout`'s direct child, full width, with only the theme. It must scroll: the shell cuts off whatever is taller than the screen. `maxWidth` goes on a div inside. A band is the root's own child, full width, its text in an inner `maxWidth` div: no negative margins, no 100vw.
- `block`, `split`: page c(0.985, 0.005). The band is `var(--accent)` or deeper, c(0.3, 0.07). Text on it is `#fff`; on a deep band one phrase may be `var(--second)`.
- `dark`: page 0.2, paper 0.26, surface 0.31, input 0.23, borders 0.4, text 0.95 and 0.78, accent and primary 0.78, primary-fg c(0.2, 0.04), softs 0.34, colorScheme 'dark'.
- Text on `--second` is dark: c(0.2, 0.04).
- Every color is a variable or `c()`, never hex.

## 3. Finish

- **Type: four sizes.** 13 notes, 15 body, 18 to 20 section titles, headline `clamp(28px, 5vw, 48px)` at lineHeight 1.05. The one figure that matters may be 44 to 64px. Weights 400, 600, 750. Figures get `fontVariantNumeric: 'tabular-nums'`.
- **Space: 4, 8, 12, 16, 24, 32, 48.** 8 inside a group, 16 to 24 between groups, 32 to 48 between sections.
- **Boxes: one level.** Separate with space or a 1px line. Border only what matters most. No box in a box.
- **Buttons:** one filled button per screen, the main action, in the band or beside what it acts on. The rest outlined or plain. Label: verb and thing, "Add BOL photo".
- **Touch:** every button, chip and input is 44px tall or more. Fixed-size tiles and icons get `flex: 'none'`.
- **Icons:** 24px SVG, `stroke="currentColor"`. No emoji or symbols such as ＋.
- **Life:** one `<style>` block with class names for what inline styles cannot do: hover, `:active{transform:scale(.97)}`, `:focus-visible{outline:3px solid var(--second);outline-offset:2px}`, `transition:.15s`, new content fading up in .2s, a moving bar while the AI works.

## 4. Must hold

- Works at 390px wide: nothing clipped or squashed.
- No text under 13px.
- No small uppercase line above a title, no numbered labels, no "EXAMPLE" tags.
