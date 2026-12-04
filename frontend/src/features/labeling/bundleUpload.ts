import { BlobReader, BlobWriter, ZipWriter } from '@zip.js/zip.js';

export async function bundleUpload(files: File[]): Promise<File> {
  const first = files[0];
  if (!first) throw new Error('업로드할 파일을 선택해 주세요.');
  if (files.length === 1 && /\.(zip|tgz|tar\.gz)$/i.test(first.name)) return first;
  if (files.some(file => /\.(zip|tgz|tar\.gz)$/i.test(file.name))) {
    throw new Error('압축 파일은 한 번에 하나씩 올려 주세요.');
  }
  const paths = files.map(file => file.webkitRelativePath || file.name);
  if (new Set(paths).size !== files.length) throw new Error('같은 경로의 파일이 있습니다. 폴더를 선택해 경로를 유지해 주세요.');
  const writer = new ZipWriter(new BlobWriter('application/zip'), { level: 0, useWebWorkers: false, dataDescriptor: false });
  let modified = 0;
  for (const file of files) {
    await writer.add(file.webkitRelativePath || file.name, new BlobReader(file), { lastModDate: new Date(file.lastModified) });
    modified = Math.max(modified,file.lastModified);
  }
  const name = (files.length === 1 ? first.name : '선택한 파일 ' + files.length + '개').slice(0, 240) + '.zip';
  return new File([await writer.close()], name, { type: 'application/zip', lastModified: modified });
}
