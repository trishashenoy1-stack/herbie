// Where Herbie floats to when a reminder is due: the middle of the screen he's on, with
// his feet about 70% of the way down, so he's hard to miss without covering the top.

/**
 * Top-left of the window when floated over.
 * @param {{x:number,y:number,width:number,height:number}} area  the display's work area
 * @param {{width:number,height:number}} size                    the window
 */
export function floatTarget(area, size) {
  const x = area.x + Math.round((area.width - size.width) / 2);
  const bottom = area.y + Math.round(area.height * 0.7);
  const y = Math.max(area.y, bottom - size.height);
  return { x, y };
}
