import { cpp } from "@codemirror/lang-cpp";
import { markdown } from "@codemirror/lang-markdown";
import { python } from "@codemirror/lang-python";
import { rust } from "@codemirror/lang-rust";
import { syntaxTree } from "@codemirror/language";
import type { Extension } from "@codemirror/state";
import {
  Decoration,
  type DecorationSet,
  MatchDecorator,
  ViewPlugin,
  type EditorView,
  type ViewUpdate,
} from "@codemirror/view";

const cudaWords = new MatchDecorator({
  regexp:
    /\b(?:__(?:global|device|host|shared|constant|managed|restrict|forceinline|noinline|launch_bounds|syncthreads)__|__syncthreads|threadIdx|blockIdx|blockDim|gridDim|warpSize)\b/g,
  decorate: (add, from, to, _match, view) => {
    if (!/Comment|String/.test(syntaxTree(view.state).resolve(from, 1).name))
      add(from, to, Decoration.mark({ class: "cm-cuda" }));
  },
});

const cuda = ViewPlugin.fromClass(
  class {
    words: DecorationSet;

    constructor(view: EditorView) {
      this.words = cudaWords.createDeco(view);
    }

    update(update: ViewUpdate) {
      this.words =
        syntaxTree(update.startState) === syntaxTree(update.state)
          ? cudaWords.updateDeco(update, this.words)
          : cudaWords.createDeco(update.view);
    }
  },
  { decorations: (plugin) => plugin.words },
);

const byEnding = {
  py: "python",
  c: "c",
  h: "c",
  cc: "cpp",
  cpp: "cpp",
  cxx: "cpp",
  hh: "cpp",
  hpp: "cpp",
  cu: "cuda",
  cuh: "cuda",
  rs: "rust",
  md: "markdown",
} as const;

export const languageOf = (path: string) =>
  Object.entries(byEnding).find(([ending]) =>
    path.toLowerCase().endsWith(`.${ending}`),
  )?.[1] ?? "text";

export const highlighting: Record<ReturnType<typeof languageOf>, Extension> = {
  python: python(),
  c: cpp(),
  cpp: cpp(),
  cuda: [cpp(), cuda],
  rust: rust(),
  markdown: markdown(),
  text: [],
};
