import { open } from 'node:fs/promises';

/** Size of a JPEG as displayed (EXIF orientation applied, as Chrome does), or null when it is not one. */
export const jpegInfo = async (file: string): Promise<{ w: number; h: number; orientation: number } | null> => {
  const fh = await open(file, 'r');
  try {
    const at = async (pos: number, n: number) => {
      const b = Buffer.alloc(n);
      const { bytesRead } = await fh.read(b, 0, n, pos);
      return b.subarray(0, bytesRead);
    };
    if ((await at(0, 2)).toString('hex') !== 'ffd8') return null;
    let pos = 2;
    let orientation = 1;
    for (;;) {
      const head = await at(pos, 4);
      if (head.length < 4 || head[0] !== 0xff) return null;
      const marker = head[1]!;
      if (marker === 0xff) { pos += 1; continue; } // fill byte
      const length = head.readUInt16BE(2);
      if (marker >= 0xc0 && marker <= 0xcf && ![0xc4, 0xc8, 0xcc].includes(marker)) {
        const sof = await at(pos + 4, 5);
        if (sof.length < 5) return null;
        const h = sof.readUInt16BE(1), w = sof.readUInt16BE(3);
        if (!w || !h) return null;
        return orientation >= 5 ? { w: h, h: w, orientation } : { w, h, orientation };
      }
      if (marker === 0xe1) orientation = exifOrientation(await at(pos + 4, length - 2)) ?? orientation;
      if (marker === 0xda || marker === 0xd9) return null;
      pos += 2 + length;
    }
  } finally {
    await fh.close();
  }
};

const exifOrientation = (b: Buffer): number | undefined => {
  if (b.length < 14 || b.toString('latin1', 0, 6) !== 'Exif\0\0') return;
  const t = b.subarray(6);
  const little = t.toString('latin1', 0, 2) === 'II';
  const u16 = (o: number) => (little ? t.readUInt16LE(o) : t.readUInt16BE(o));
  const ifd = little ? t.readUInt32LE(4) : t.readUInt32BE(4);
  if (ifd + 2 > t.length) return;
  for (let i = 0, n = u16(ifd); i < n; i++) {
    const e = ifd + 2 + i * 12;
    if (e + 12 > t.length) return;
    if (u16(e) === 0x0112) {
      const v = u16(e + 8);
      return v >= 1 && v <= 8 ? v : undefined;
    }
  }
};
