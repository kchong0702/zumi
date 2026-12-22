# Keycloak theme

The `zumi` login theme for Keycloak, built with [Keycloakify](https://docs.keycloakify.dev) (React and Vite). It draws its own sign in, sign up, password reset and new password pages. Every other Keycloak page, such as errors, one-time codes or sign out, shows Keycloakify's default page inside the same frame.

The source follows ops-web's layout:

- `src/login/KcPage.tsx` picks the page for Keycloak's `pageId`, and `src/login/KcContext.ts` types what Keycloak sends. Keycloakify's generated `src/kc.gen.tsx` loads both from `src/login/`, so they stay there.
- `src/app/Template.tsx` draws the frame: the header with the app name and the light and dark switch, the heading, and the card with Keycloak's message.
- `src/features/auth/pages/` holds the four pages the theme draws itself, and `src/features/auth/components/` the password field, strength meter and sign-in provider buttons they share.
- `src/shared/` holds the icons and the app name lookup.
- Styles are plain CSS. `src/shared/theme/tokens.css` holds the dark and light colours, `base.css` the page and element defaults, and `forms.css` the fields, inputs, buttons and links. `forms.css` stays global because `src/login/KcPage.tsx` hands its class names to Keycloak's default pages. Styles used by one component sit beside it as a CSS module, such as `src/app/Template.module.css`.
- `src/i18n/locales/en.json` holds the theme's text, which `src/i18n/index.ts` hands to Keycloakify.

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

Keycloak imports the realm only when it doesn't exist yet. A Keycloak that ran before this theme keeps its old `zumi` realm, so it still shows the built-in pages: set **Realm settings → Themes → Login theme** to `zumi` in the admin console, or drop the `keycloak` schema so the realm is imported again (see [Changing the realm](../../README.md#changing-the-realm)).

## Checks

```bash
pnpm nx run-many -t lint typecheck format:check -p keycloak-theme
```
