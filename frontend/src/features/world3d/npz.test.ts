import { describe, expect, it } from 'vitest';
import { NpzError, readNpzPoints } from './npz';

// Generated with numpy 2.5.5 (like A2D2 scans: `points` N × 3 plus other members). Local headers carry zip64
// extras with 0xFFFFFFFF sizes, as numpy writes them. Row 4 holds a NaN and must be dropped.
//   np.savez(f, points=pts, reflectance=refl)                                         (stored, float64, C order)
//   np.savez_compressed(f, points=np.asfortranarray(pts.astype(np.float32)), ...)      (deflated, float32, F order)
const STORED = 'UEsDBC0AAAAAAAAAIQCAJ+Jc//////////8KABQAcG9pbnRzLm5weQEAEAD4AAAAAAAAAPgAAAAAAAAAk05VTVBZAQB2AHsnZGVzY3InOiAnPGY4JywgJ2ZvcnRyYW5fb3JkZXInOiBGYWxzZSwgJ3NoYXBlJzogKDUsIDMpLCB9ICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgIAoAAAAAAAAlQAAAAAAAAPS/mpmZmZmZ+b8AAAAAAAAoQAAAAAAAAARAAAAAAAAA0D8AAAAAAAA+QAAAAAAAAAAAAAAAAAAA+L8AAAAAAAD4fwAAAAAAAPA/AAAAAAAA8D8AAAAAAAAUQAAAAAAAAAjAAAAAAAAA8D9QSwMELQAAAAAAAAAhAA/Dnjv//////////w8AFAByZWZsZWN0YW5jZS5ucHkBABAAqAAAAAAAAACoAAAAAAAAAJNOVU1QWQEAdgB7J2Rlc2NyJzogJzxmOCcsICdmb3J0cmFuX29yZGVyJzogRmFsc2UsICdzaGFwZSc6ICg1LCksIH0gICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAKmpmZmZmZuT+amZmZmZnJPzMzMzMzM9M/mpmZmZmZ2T8AAAAAAADgP1BLAQItAy0AAAAAAAAAIQCAJ+Jc+AAAAPgAAAAKAAAAAAAAAAAAAACAAQAAAABwb2ludHMubnB5UEsBAi0DLQAAAAAAAAAhAA/DnjuoAAAAqAAAAA8AAAAAAAAAAAAAAIABNAEAAHJlZmxlY3RhbmNlLm5weVBLBQYAAAAAAgACAHUAAAAdAgAAAAA=';
const DEFLATED = 'UEsDBC0AAAAIAAAAIQBHFBu3//////////8KABQAcG9pbnRzLm5weQEAEAC8AAAAAAAAAHMAAAAAAAAAm+wX6hsQychQxlCtnpJanFykbqWgbpNmoq6joJ6WX1RSlJgXn1+UkgoSDykqTQUKF2ckFqQCuRqmOgrGmjoKtQrkAy4GBg1HBgYHIP4AxAfqGRgWOADxfgYGBSANAg32QPkDZ8+cAYo12AHV7IeINdgDAFBLAwQtAAAACAAAACEAD8OeO///////////DwAUAHJlZmxlY3RhbmNlLm5weQEAEACoAAAAAAAAAFoAAAAAAAAAm+wX6hsQychQxlCtnpJanFykbqWgbpNmoa6joJ6WX1RSlJgXn1+UkgoSd0vMKU4FihdnJBakAvkapjqaOgq1ChQArlkzQWCnPYQ+aW8MBpeh/Jv2DGDwwB4AUEsBAi0DLQAAAAgAAAAhAEcUG7dzAAAAvAAAAAoAAAAAAAAAAAAAAIABAAAAAHBvaW50cy5ucHlQSwECLQMtAAAACAAAACEAD8OeO1oAAACoAAAADwAAAAAAAAAAAAAAgAGvAAAAcmVmbGVjdGFuY2UubnB5UEsFBgAAAAACAAIAdQAAAEoBAAAAAA==';
const EXPECTED = [10.5, -1.25, -1.6, 12, 2.5, 0.25, 30, 0, -1.5, 5, -3, 1];

const bytes = (b64: string) => Uint8Array.from(atob(b64), c => c.charCodeAt(0)).buffer;

describe('A2D2 NPZ reader', () => {
  it('reads stored float64 C-order points and drops non-finite rows', async () => {
    const points = await readNpzPoints(bytes(STORED));
    expect(points).toBeInstanceOf(Float32Array);
    expect([...points].map(v => Math.round(v * 1e4) / 1e4)).toEqual(EXPECTED);
  });

  it('reads deflated float32 Fortran-order points', async () => {
    const points = await readNpzPoints(bytes(DEFLATED));
    expect([...points].map(v => Math.round(v * 1e4) / 1e4)).toEqual(EXPECTED);
  });

  it('rejects archives without points and non-ZIP data', async () => {
    await expect(readNpzPoints(bytes(STORED), 'missing.npy')).rejects.toThrow(NpzError);
    await expect(readNpzPoints(bytes(STORED), 'reflectance.npy')).rejects.toThrow(/N × 3/);
    await expect(readNpzPoints(new Uint8Array(40).buffer)).rejects.toThrow(NpzError);
  });
});
