// Sticky header: measure the panel and pin it below the toolbar.
export function pinPanel(panel, toolbar) {
  const style = window.getComputedStyle(panel);
  const height = parseFloat(style.totalHeight) || panel.offsetHeight;
  const offset = parseFloat(window.getComputedStyle(toolbar).height);
  panel.style.top = `${offset}px`;
  panel.style.maxHeight = `calc(100vh - ${offset + height}px)`;
  return height;
}
