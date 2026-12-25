# Getting started

Read [the architecture overview](../architecture/overview.md) for how the theme is put together.

## Building

The build needs Java 21 and Maven, pinned in the root `mise.toml`. Run `mise install` once, then:

```bash
mise exec -- pnpm nx run keycloak-theme:build
```

It writes `dist_keycloak/zumi-keycloak-theme.jar`.

## Seeing changes locally

The root `docker-compose.yaml` mounts `dist_keycloak` into Keycloak's `providers` folder. Keycloak loads providers only when it starts, so build and then restart it:

```bash
mise exec -- pnpm nx run keycloak-theme:build
docker compose restart keycloak
```

Keycloak imports the realm only when it doesn't exist yet. A Keycloak that ran before this theme keeps its old `zumi` realm, so it still shows the built-in pages: set **Realm settings → Themes → Login theme** to `zumi` in the admin console, or drop the `keycloak` schema so the realm is imported again (see [Changing the realm](../../../../README.md#changing-the-realm)).

## Checks

```bash
pnpm nx run-many -t lint typecheck format:check -p keycloak-theme
```

There are no tests. Look at each page you changed in a local Keycloak, in dark and light.
