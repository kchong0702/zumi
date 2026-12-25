# Coding guidelines

These rules apply to all code in the Keycloak theme. For how it is put together, read [the architecture overview](../architecture/overview.md).

## Follow the library's convention

Before you build a mechanism, check whether Keycloakify or React already has one, and use it the way its documentation shows. If none fits, look for a maintained package before writing your own, and name the options you checked in the PR.

## Simplicity

- Write the plainest code that does the job. Add an abstraction only when the task needs it now.
- Write something that is used in only one place inline, unless a separate function makes the code easier to read or test.
- Make the smallest change that does the task. Don't move, rename or remove anything the task didn't ask for.
- Remove files and code that nothing uses anymore.
- Write no comments and no file headers. If code needs one, rename or restructure it.

## React

- Put a page in `src/features/auth/pages/` and a part that pages share in `src/features/auth/components/`. Keep `src/shared/` for what is not about signing in.
- Leave `KcPage.tsx` and `KcContext.ts` in `src/login/`, where Keycloakify looks for them, and never edit `src/kc.gen.tsx`.
- Default-export a component from a file of its name. Define a helper above the code that uses it.
- Put a blank line between the logical steps of a function, and before what it returns.
- Import with the `@/` alias, except a CSS module beside its component.
- Don't use `any` or the non-null `!`. Handle the missing case.
- Send the form straight to the address Keycloak gives in `kcContext.url`. Never call Keycloak from code.

## Text

- Put every text the user reads in `src/i18n/locales/`, in every language there, and read it with `msg` or `msgStr`.
- Take the app's name from `appName`. Never write "Zumi" in a page.

## Styles

- Write plain CSS. Take a colour from `tokens.css`, and add it there when dark and light need different values.
- Style one component with a CSS module beside it. Put a style in `forms.css` only when Keycloak's default pages use it too.
- Check every change in dark and light.

## Formatting and lint

oxfmt formats the code. oxlint and `tsc` must report nothing. Fix a lint rather than allow it.

## Git

- Use Conventional Commits: `type(scope): summary`, with `feat`, `fix`, `refactor` or `chore`, and `keycloak-theme` as the scope.
- Rebase onto the base branch. Never merge it in. Force-push only after a rebase, with `--force-with-lease`.
- Show the change in the PR with screenshots of the pages, in dark and light.
