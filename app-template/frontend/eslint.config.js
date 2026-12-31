import react from "@eslint-react/eslint-plugin";
import js from "@eslint/js";
import a11y from "eslint-plugin-jsx-a11y";
import playwright from "eslint-plugin-playwright";
import hooks from "eslint-plugin-react-hooks";
import tseslint from "typescript-eslint";

export default tseslint.config(
  // Paths start at the folder ESLint runs in: the repo root in the factory, frontend/ in most editors.
  // Exact names on purpose: with a pattern, any file could skip the check by its name.
  { ignores: ["", "frontend/"].flatMap((at) => [`${at}dist/**`, `${at}eslint.config.js`, `${at}vite.config.ts`,
    `${at}playwright.config.ts`, `${at}vitest.config.ts`, `${at}vitest.setup.ts`]) },
  js.configs.recommended,
  ...tseslint.configs.recommendedTypeChecked, // needs type information; finds forgotten awaits, for example
  hooks.configs.flat.recommended,
  a11y.flatConfigs.recommended,
  react.configs["recommended-typescript"],
  {
    languageOptions: { parserOptions: { projectService: true, tsconfigRootDir: import.meta.dirname } },
    // Comments such as "eslint-disable" have no effect, so nobody can switch a rule off quietly.
    linterOptions: { noInlineConfig: true },
    rules: {
      "no-eval": "error",
      "no-implied-eval": "error",
      "no-self-compare": "error",
      "@typescript-eslint/ban-ts-comment": ["error", { "ts-expect-error": true, "ts-ignore": true, "ts-nocheck": true }],
    },
  },
  // Tests are written before the code they import exists, so rules that need its types can't work there.
  { files: ["tests/**", "frontend/tests/**", "e2e/**", "frontend/e2e/**"], ...tseslint.configs.disableTypeChecked },
  {
    ...playwright.configs["flat/recommended"],
    files: ["e2e/**", "frontend/e2e/**"],
    rules: {
      ...playwright.configs["flat/recommended"].rules,
      "playwright/expect-expect": "error", // a test without expect() checks nothing
      "playwright/no-wait-for-timeout": "error", // waiting a fixed time makes tests slow, and fail at random
      "react-hooks/rules-of-hooks": "off", // Playwright has a function called "use" that isn't a React hook
      "@eslint-react/rules-of-hooks": "off",
    },
  },
);
