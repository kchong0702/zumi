import { Play } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useParams } from "react-router";
import button from "@/shared/components/button.module.css";
import StateMessage from "@/shared/components/StateMessage";
import { cn } from "@/shared/lib/cn";
import type { ExperimentDetails } from "../api/experiments";
import AddToNote from "../components/AddToNote";
import CodeEditor from "../components/CodeEditor";
import FileTree from "../components/FileTree";
import RunPanel from "../components/RunPanel";
import {
  useAddedTo,
  useDrafts,
  useExperiment,
  useExperimentFiles,
  useRunExperiment,
} from "../hooks/useExperiment";
import { languageOf } from "../lib/languages";
import styles from "./ExperimentPage.module.css";

function OpenExperiment({
  name,
  experiment,
}: {
  name: string;
  experiment: ExperimentDetails;
}) {
  const { t } = useTranslation();
  const { runs, scriptPath } = experiment;
  const added = useAddedTo(name);
  const { data: saved = [] } = useExperimentFiles(name);
  const [path, setPath] = useState(scriptPath);
  const [reopened, setReopened] = useState(0);
  const { drafts, setDraft, save } = useDrafts(name);
  const run = useRunExperiment(name);
  const deleted = Object.entries(drafts)
    .filter(([path]) => !saved.some((found) => found.path === path))
    .map(([path, { text, sha }]) => ({ path, sha, content: text }));
  const files = [...saved, ...deleted];
  const file = files.find((found) => found.path === path) ?? files[0];
  const draft = file && drafts[file.path];
  const edited = [...experiment.editedFiles, ...Object.keys(drafts)];
  const [problem] = Object.entries(drafts).filter(([, found]) => found.problem);
  const [latest] = runs;
  const status = run.isPending ? "running" : latest?.verdict;
  const cannotRun = !scriptPath.endsWith(".py")
    ? "onlyPython"
    : !saved.some((found) => found.path === scriptPath) && "scriptMissing";
  const language = file && languageOf(file.path);

  return (
    <main className={styles.page}>
      <div className={styles.top}>
        <div className={styles.about}>
          {status && (
            <p className={cn(styles.status, styles[status])}>
              {t(`experiments.status.${status}`, { number: runs.length })}
            </p>
          )}
          <h1 className={styles.claim}>
            {t("experiments.claim", { claim: latest?.claim })}
          </h1>
          <p className={styles.folder}>
            {t(
              problem
                ? "experiments.notSaved"
                : Object.keys(drafts).length
                  ? "experiments.saving"
                  : "experiments.saved",
              { folder: `experiments/${name}` },
            )}
          </p>
        </div>
        <div className={styles.actions}>
          <AddToNote
            name={name}
            run={latest && latest.verdict !== "failed" ? latest.run : null}
            added={added}
            className={button.outline}
          />
          <button
            type="button"
            className={button.primary}
            disabled={
              run.isPending ||
              save.isPending ||
              Boolean(cannotRun) ||
              (problem && problem[1].problem !== "failed")
            }
            onClick={() => void run.start(save.mutateAsync)}
          >
            <Play size={12} />
            {t(run.isPending ? "experiments.running" : "experiments.run")}
          </button>
        </div>
      </div>
      {problem ? (
        <div role="alert" className={styles.strip}>
          {t(`experiments.problems.${problem[1].problem ?? "failed"}`, {
            file: problem[0],
          })}
          {problem[1].problem === "changed" ? (
            <>
              <button
                type="button"
                className={button.quiet}
                onClick={() => {
                  const newest = files.find(({ path }) => path === problem[0]);
                  if (newest)
                    setDraft(problem[0], {
                      text: problem[1].text,
                      sha: newest.sha,
                    });
                }}
              >
                {t("experiments.keepMine")}
              </button>
              <button
                type="button"
                className={button.quiet}
                onClick={() => {
                  setDraft(problem[0], null);
                  setReopened(reopened + 1);
                }}
              >
                {t("experiments.useOther")}
              </button>
            </>
          ) : problem[1].problem === "deleted" ? (
            <button
              type="button"
              className={button.quiet}
              onClick={() => setDraft(problem[0], null)}
            >
              {t("experiments.discard")}
            </button>
          ) : (
            <button
              type="button"
              className={button.quiet}
              disabled={save.isPending}
              onClick={() => save.mutate()}
            >
              {t("common.retry")}
            </button>
          )}
        </div>
      ) : cannotRun ? (
        <p className={styles.strip}>
          {t(`experiments.cannotRun.${cannotRun}`, { script: scriptPath })}
        </p>
      ) : (
        !run.isPending &&
        (experiment.edited || Object.keys(drafts).length > 0) && (
          <p className={styles.strip}>
            {t(added.length ? "experiments.rerunNote" : "experiments.rerun")}
          </p>
        )
      )}
      <div className={styles.workspace}>
        <nav className={styles.files} aria-label={t("experiments.files")}>
          <p className={styles.root}>{name}</p>
          <FileTree
            paths={files.map((found) => found.path)}
            open={file?.path ?? ""}
            edited={edited}
            onOpen={setPath}
          />
        </nav>
        <div className={styles.code}>
          {file && language && (
            <>
              <div className={styles.head}>
                <span className={styles.path}>{file.path}</span>
                {edited.includes(file.path) && (
                  <span className={styles.edited}>
                    {t("experiments.editedFile")}
                  </span>
                )}
                <span className={styles.language}>
                  {t(`experiments.languages.${language}`)}
                </span>
              </div>
              {file.content === null ? (
                <StateMessage>{t("experiments.notText")}</StateMessage>
              ) : (
                <CodeEditor
                  key={`${file.path} ${reopened}`}
                  path={file.path}
                  text={draft?.text ?? file.content}
                  onChange={(text) =>
                    setDraft(file.path, {
                      text,
                      sha: draft?.sha ?? file.sha,
                      ...(draft?.problem !== "failed" && {
                        problem: draft?.problem,
                      }),
                    })
                  }
                />
              )}
            </>
          )}
          <RunPanel
            key={run.submittedAt}
            experiment={experiment}
            running={run.isPending ? run.output : null}
            error={run.error}
          />
        </div>
      </div>
    </main>
  );
}

export default function ExperimentPage() {
  const { t } = useTranslation();
  const { name = "" } = useParams();
  const experiment = useExperiment(name);
  const files = useExperimentFiles(name);

  if (experiment.data && files.data)
    return (
      <OpenExperiment key={name} name={name} experiment={experiment.data} />
    );
  if (experiment.isError || files.isError)
    return (
      <StateMessage role="alert">
        {t("experiments.openFailed")}
        <button
          type="button"
          className={button.outline}
          onClick={() => {
            void experiment.refetch();
            void files.refetch();
          }}
        >
          {t("common.retry")}
        </button>
      </StateMessage>
    );
  return <StateMessage role="status">{t("common.loading")}</StateMessage>;
}
