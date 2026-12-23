# Desktop

The desktop app people use Zumi from. It is built with Tauri: a small Rust side that signs the user in, and a React app in the system's webview for everything they see.

- [Architecture](docs/architecture/overview.md): the two sides, sign-in, chat, the marketplace and the theme.
- [Getting started](docs/development/getting-started.md): running, building and checking the app.
- [Coding guidelines](docs/development/coding-guidelines.md): how the React and Rust code is written.

```bash
pnpm exec nx run desktop:dev
```
