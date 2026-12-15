export interface SpringConfig {
  stiffness: number;
  damping: number;
  mass: number;
}

export interface SpringState {
  x: number;
  v: number;
}

/**
 * Advances one damped spring towards `target` by `dt` seconds.
 * Semi-implicit Euler with a sub-step cap so a long frame never explodes.
 */
export function stepSpring(
  state: SpringState,
  target: number,
  { stiffness, damping, mass }: SpringConfig,
  dt: number,
): void {
  let remaining = Math.min(dt, 0.05);
  const h = 1 / 240;
  while (remaining > 0) {
    const step = Math.min(h, remaining);
    const force = (target - state.x) * stiffness - state.v * damping;
    state.v += (force / mass) * step;
    state.x += state.v * step;
    remaining -= step;
  }
}
