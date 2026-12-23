export const wikiPath = (path: string) =>
  path.split("/").map(encodeURIComponent).join("/");

export const noteLink = (path: string) => `/notes/${wikiPath(path)}`;
