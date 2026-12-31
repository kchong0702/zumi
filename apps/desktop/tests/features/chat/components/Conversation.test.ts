import { QueryClientProvider } from "@tanstack/react-query";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, expect, test } from "vitest";
import type { Message } from "@/features/chat/api/chat";
import Conversation from "@/features/chat/components/Conversation";
import { threadQueryOptions } from "@/features/chat/queries/chat";
import { messagesQueryOptions } from "@/features/chat/queries/messages";
import { preferencesQueryOptions } from "@/shared/api/preferences";
import { queryClient } from "@/shared/api/queryClient";
import "@/i18n";
import { preferences } from "../../../shared/preferences";

const said = (content: Message["content"], scheduled = false): Message => ({
  id: JSON.stringify(content),
  runId: JSON.stringify(content),
  role: "user",
  content,
  scheduled,
  createdAt: "2026-12-23T09:00:00Z",
});

const seed = (id: string, content: Message["content"], subject?: string) => {
  queryClient.setQueryData(threadQueryOptions(subject).queryKey, { id });
  queryClient.setQueryData(messagesQueryOptions(id).queryKey, {
    pages: [[said(content)]],
    pageParams: [null],
  });
};

const show = (subject?: string) =>
  renderToStaticMarkup(
    createElement(
      QueryClientProvider,
      { client: queryClient },
      createElement(Conversation, { subject }),
    ),
  );

beforeEach(() => {
  seed("general", "Plan my day");
  seed("kubernetes", "What is a pod?", "Kubernetes");
  seed("argocd", "What is a sync wave?", "ArgoCD");
});

afterEach(() => queryClient.clear());

test("a subject's chat shows its own messages and asks about that subject", () => {
  const html = show("Kubernetes");

  expect(html).toContain("What is a pod?");
  expect(html).toContain('aria-label="Ask about Kubernetes"');
  expect(html).not.toMatch(/Plan my day|sync wave/);
});

test("the general chat shows no subject's messages", () => {
  const html = show();

  expect(html).toContain("Plan my day");
  expect(html).not.toMatch(/What is a pod|sync wave|Ask about/);
});

test("a message from history shows its text and the names of its files", () => {
  seed("general", [
    { type: "text", text: "Sum this up" },
    {
      type: "document",
      source: {
        type: "file",
        value: "a".repeat(64),
        provider: "zumi",
        mimeType: "application/pdf",
      },
      metadata: { filename: "slides.pdf" },
    },
  ]);

  const html = show();

  expect(html).toMatch(/Sum this up.*Attached files.*slides\.pdf/);
});

test("a job's message is shown as from the schedule", () => {
  queryClient.setQueryData(messagesQueryOptions("general").queryKey, {
    pages: [[said("Send me a brief", true)]],
    pageParams: [null],
  });

  expect(show()).toMatch(/From your schedule.*Send me a brief/);
  expect(show("Kubernetes")).not.toContain("From your schedule");
});

test("only Zumi's chat lets the user pick when to be asked first", () => {
  queryClient.setQueryData(preferencesQueryOptions.queryKey, {
    ...preferences,
    approvals: "always_approve",
  });
  const control = "When should Zumi ask you first? Always approve";

  expect(show()).toContain(control);
  expect(show("Kubernetes")).not.toContain("When should Zumi ask");
});

test("with Research off a subject's chat stays readable but takes no questions", () => {
  queryClient.setQueryData(preferencesQueryOptions.queryKey, {
    ...preferences,
    capabilitiesOff: ["research"],
  });
  const html = show("Kubernetes");

  expect(html).toContain("What is a pod?");
  expect(html).toContain("Research is off. Turn it on to use this.");
  expect(html).toContain("Open Capabilities");
  expect(html).not.toContain("Ask about Kubernetes");
  expect(show()).toContain('aria-label="Message Zumi"');
});

test("when to be asked isn't shown before it is known", () => {
  expect(show()).not.toContain("When should Zumi ask");
});
