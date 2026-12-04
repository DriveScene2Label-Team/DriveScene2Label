/**
 * Minimal reader for the A2D2 LiDAR archive served by GET …/camera-frames/{frame}/lidar.
 *
 * The file is a NumPy `.npz` (a ZIP of `.npy` members, stored or deflated; numpy writes zip64 extras). Only the
 * `points.npy` member (N × 3, x forward / y left / z up in the front-center camera-view frame, metres) is read,
 * matching ai-server/ingest/a2d2.py. Returns interleaved xyz as Float32Array; non-finite rows are dropped.
 */
export const MAX_POINTS = 300_000;

export class NpzError extends Error {}

const SIG_EOCD = 0x06054b50, SIG_CENTRAL = 0x02014b50, SIG_LOCAL = 0x04034b50;

interface Member { name: string; method: number; compressedSize: number; size: number; localOffset: number }

function centralDirectory(view: DataView): Member[] {
  const min = Math.max(0, view.byteLength - 22 - 0xffff);
  let eocd = -1;
  for (let i = view.byteLength - 22; i >= min; i--) if (view.getUint32(i, true) === SIG_EOCD) { eocd = i; break; }
  if (eocd < 0) throw new NpzError('ZIP 끝 레코드가 없어요.');
  let count = view.getUint16(eocd + 10, true);
  let offset = view.getUint32(eocd + 16, true);
  if (offset === 0xffffffff || count === 0xffff) {
    // zip64 end-of-central-directory locator sits right before the EOCD record.
    const locator = eocd - 20;
    if (locator < 0 || view.getUint32(locator, true) !== 0x07064b50) throw new NpzError('zip64 위치 정보가 없어요.');
    const record = Number(view.getBigUint64(locator + 8, true));
    count = Number(view.getBigUint64(record + 32, true));
    offset = Number(view.getBigUint64(record + 48, true));
  }
  const members: Member[] = [];
  let p = offset;
  for (let n = 0; n < count; n++) {
    if (view.getUint32(p, true) !== SIG_CENTRAL) throw new NpzError('ZIP 목록이 손상됐어요.');
    const method = view.getUint16(p + 10, true);
    let compressedSize = view.getUint32(p + 20, true);
    let size = view.getUint32(p + 24, true);
    const nameLength = view.getUint16(p + 28, true), extraLength = view.getUint16(p + 30, true), commentLength = view.getUint16(p + 32, true);
    let localOffset = view.getUint32(p + 42, true);
    const name = new TextDecoder().decode(new Uint8Array(view.buffer, view.byteOffset + p + 46, nameLength));
    // zip64 extra (0x0001) carries, in order, only the fields that are 0xFFFFFFFF in the fixed header.
    for (let e = p + 46 + nameLength; e + 4 <= p + 46 + nameLength + extraLength;) {
      const id = view.getUint16(e, true), length = view.getUint16(e + 2, true);
      if (id === 1) {
        let q = e + 4;
        if (size === 0xffffffff) { size = Number(view.getBigUint64(q, true)); q += 8; }
        if (compressedSize === 0xffffffff) { compressedSize = Number(view.getBigUint64(q, true)); q += 8; }
        if (localOffset === 0xffffffff) localOffset = Number(view.getBigUint64(q, true));
      }
      e += 4 + length;
    }
    members.push({ name, method, compressedSize, size, localOffset });
    p += 46 + nameLength + extraLength + commentLength;
  }
  return members;
}

async function memberBytes(buffer: ArrayBuffer, member: Member): Promise<Uint8Array> {
  const view = new DataView(buffer);
  const at = member.localOffset;
  if (view.getUint32(at, true) !== SIG_LOCAL) throw new NpzError('ZIP 항목 헤더가 손상됐어요.');
  const start = at + 30 + view.getUint16(at + 26, true) + view.getUint16(at + 28, true);
  if (start + member.compressedSize > buffer.byteLength) throw new NpzError('ZIP 항목이 잘렸어요.');
  const raw = new Uint8Array(buffer, start, member.compressedSize);
  if (member.method === 0) return raw;
  if (member.method !== 8) throw new NpzError(`지원하지 않는 압축 방식(${member.method})이에요.`);
  const source = new ReadableStream<BufferSource>({ start(controller) { controller.enqueue(raw.slice()); controller.close(); } });
  const stream = source.pipeThrough(new DecompressionStream('deflate-raw'));
  const out = new Uint8Array(await new Response(stream).arrayBuffer());
  if (out.byteLength !== member.size) throw new NpzError('압축 해제 크기가 맞지 않아요.');
  return out;
}

/** Parses an `.npy` N × 3 float/int array into interleaved Float32 xyz. */
export function readNpy(bytes: Uint8Array): Float32Array {
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  if (bytes[0] !== 0x93 || new TextDecoder().decode(bytes.subarray(1, 6)) !== 'NUMPY') throw new NpzError('npy 형식이 아니에요.');
  const major = bytes[6];
  const headerLength = major === 1 ? view.getUint16(8, true) : view.getUint32(8, true);
  const dataStart = (major === 1 ? 10 : 12) + headerLength;
  const header = new TextDecoder().decode(bytes.subarray(major === 1 ? 10 : 12, dataStart));
  const descr = /'descr':\s*'([<>|=]?)([fiu])(\d)'/.exec(header);
  const shape = /'shape':\s*\(([^)]*)\)/.exec(header)?.[1]!.split(',').map(v => v.trim()).filter(Boolean).map(Number);
  const fortran = /'fortran_order':\s*True/.test(header);
  if (!descr || !shape) throw new NpzError('점군 배열 정보를 읽지 못했어요.');
  if (descr[1] === '>') throw new NpzError('big-endian 점군은 지원하지 않아요.');
  const kind = descr[2]!, size = Number(descr[3]);
  const [rows = 0, cols = 0] = shape;
  if (shape.length !== 2 || cols !== 3 || rows <= 0 || rows > MAX_POINTS) throw new NpzError(`점군은 N × 3이어야 해요 (${shape.join(' × ')}).`);
  if (dataStart + rows * cols * size > bytes.byteLength) throw new NpzError('점군 데이터가 잘렸어요.');
  const read: (offset: number) => number =
    kind === 'f' && size === 8 ? o => view.getFloat64(o, true)
    : kind === 'f' && size === 4 ? o => view.getFloat32(o, true)
    : kind === 'i' && size === 4 ? o => view.getInt32(o, true)
    : kind === 'i' && size === 2 ? o => view.getInt16(o, true)
    : (() => { throw new NpzError(`지원하지 않는 점군 형식(${kind}${size})이에요.`); })();
  const out = new Float32Array(rows * 3);
  let kept = 0;
  for (let r = 0; r < rows; r++) {
    const xyz = [0, 1, 2].map(c => read(dataStart + (fortran ? c * rows + r : r * 3 + c) * size));
    if (!xyz.every(Number.isFinite)) continue;
    out[kept * 3] = xyz[0]!; out[kept * 3 + 1] = xyz[1]!; out[kept * 3 + 2] = xyz[2]!;
    kept++;
  }
  return kept === rows ? out : out.slice(0, kept * 3);
}

export async function readNpzPoints(buffer: ArrayBuffer, member = 'points.npy'): Promise<Float32Array> {
  const entry = centralDirectory(new DataView(buffer)).find(m => m.name === member);
  if (!entry) throw new NpzError(`점군 파일에 ${member}가 없어요.`);
  return readNpy(await memberBytes(buffer, entry));
}
