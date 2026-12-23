export function isWebAddress(address: string) {
  return /^https?:\/\//i.test(address);
}
