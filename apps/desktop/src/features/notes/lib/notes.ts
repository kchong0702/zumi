import type { Topic } from "@/shared/api/topics";
import { isWebAddress } from "@/shared/lib/isWebAddress";
import type { Citation, ListedNote, Source } from "../api/notes";

export const wikiPath = (path: string) =>
  path.split("/").map(encodeURIComponent).join("/");

export const noteLink = (path: string) => `/notes/${wikiPath(path)}`;

export const citedSources = (citations: Pick<Citation, "sourceId">[]) => [
  ...new Set(citations.map(({ sourceId }) => sourceId)),
];

export const sourceTitle = ({
  title,
  address,
}: Pick<Source, "title" | "address">) =>
  title ?? (isWebAddress(address) ? address : null);

export function levelOf(
  { title, path }: Pick<ListedNote, "title" | "path">,
  topics: Topic[],
) {
  const names = [title, path.replace(/^.*\/|\.md$/g, "")].map((name) =>
    name.toLowerCase(),
  );
  return (
    topics.find(({ topic }) => names.includes(topic.toLowerCase()))?.level ??
    "new"
  );
}

const byName = (one: string, other: string) => one.localeCompare(other);

export function notesBySubject(notes: ListedNote[]) {
  const within = (subject: string | null) =>
    notes
      .filter((note) => note.subject === subject)
      .sort((one, other) => byName(one.title, other.title));
  return {
    subjects: [...new Set(notes.flatMap(({ subject }) => subject ?? []))]
      .sort(byName)
      .map((subject) => ({ subject, notes: within(subject) })),
    others: within(null),
  };
}
