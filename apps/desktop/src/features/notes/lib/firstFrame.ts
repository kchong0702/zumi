export async function firstFrame(picture: Blob) {
  const frame = await createImageBitmap(picture);
  const canvas = new OffscreenCanvas(frame.width, frame.height);
  canvas.getContext("2d")?.drawImage(frame, 0, 0);
  return canvas.convertToBlob();
}
