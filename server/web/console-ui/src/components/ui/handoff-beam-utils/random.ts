function hash(n: number): number {
  const x = Math.sin(n * 127.1 + 311.7) * 43758.5453;
  return x - Math.floor(x);
}

/** Smooth seeded 1D value noise in [0, 1]. Same seed, same curve, every call. */
export function valueNoise1D(seed: number): (x: number) => number {
  return (x: number) => {
    const i = Math.floor(x);
    const f = x - i;
    const a = hash(seed + i);
    const b = hash(seed + i + 1);
    const t = f * f * (3 - 2 * f);
    return a + (b - a) * t;
  };
}
