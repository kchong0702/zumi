# Keycloak theme

The `zumi` login theme for Keycloak, built with [Keycloakify](https://docs.keycloakify.dev) (React and Vite). It draws its own sign in, sign up, password reset and new password pages. Every other Keycloak page, such as errors, one-time codes or sign out, shows Keycloakify's default page inside the same frame.

- `src/login/Template.tsx` draws the frame: the header with the app name and the light and dark switch, the heading, and the card with Keycloak's message.
- `src/login/pages/` holds the four pages the theme draws itself.
- `src/login/i18n.ts` holds the theme's text.

## Building

The build needs Java 21 and Maven, pinned in the root `mise.toml`. Run `mise install` once, then:

```bash
mise exec -- pnpm nx run keycloak-theme:build
```

It writes `dist_keycloak/zumi-keycloak-theme.jar`, built for Keycloak 26 only.

## The app name

The header and the sublines show the name of the app the user is signing in to. It is the client's **Name** in the admin console: `zumi-app` is named "Zumi". A client without a name falls back to the realm's display name, then to the realm's name. Another app that signs in through this Keycloak shows its own name when its client has one.

## Seeing changes locally

The root `docker-compose.yaml` mounts `dist_keycloak` into Keycloak's `providers` folder. Keycloak loads providers only when it starts, so build and then restart it:

```bash
mise exec -- pnpm nx run keycloak-theme:build
docker compose restart keycloak
```

Keycloak imports the realm only when it doesn't exist yet. A Keycloak that ran before this theme keeps its old `zumi` realm, so it still shows the built-in pages: set **Realm settings → Themes → Login theme** to `zumi` in the admin console, or drop the `keycloak` schema so the realm is imported again (see [`infra/keycloak/README.md`](../../infra/keycloak/README.md)).

## Checks

```bash
pnpm nx run-many -t lint typecheck format:check -p keycloak-theme
```
