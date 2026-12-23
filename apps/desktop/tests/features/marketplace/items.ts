import type { MarketplaceItem } from "@/features/marketplace/api/marketplace";

export const skill: MarketplaceItem = {
  id: "weekly-review",
  kind: "skill",
  name: "Weekly review",
  description: "Sums up your week.",
  category: "Productivity",
  version: "1.1",
  publisher: "Zumi",
  instruction: "List what got done.",
  transport: null,
  url: null,
  tools: [],
  permissions: [
    { kind: "reads", text: "Your calendar" },
    { kind: "runs", text: "Instructions only, no code" },
  ],
  status: "available",
  provider: null,
  account: null,
};

export const server: MarketplaceItem = {
  id: "acme-mail",
  kind: "mcp",
  name: "Acme Mail",
  description: "Reads mail and writes drafts.",
  category: "Work",
  version: "1.0",
  publisher: "Acme",
  instruction: null,
  transport: "HTTP",
  url: "https://mcp.acme.test/mail",
  tools: ["search_threads", "create_draft"],
  permissions: [{ kind: "keys", text: "Kept by Zumi" }],
  status: "available",
  provider: { id: "acme", name: "Acme" },
  account: null,
};
