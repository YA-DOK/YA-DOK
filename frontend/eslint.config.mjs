import { defineConfig, globalIgnores } from "eslint/config";
import nextVitals from "eslint-config-next/core-web-vitals";
import nextTs from "eslint-config-next/typescript";

const eslintConfig = defineConfig([
  ...nextVitals,
  ...nextTs,
  // Node test and helper scripts are CommonJS / plain Node, not app code.
  {
    files: ["scripts/**/*.{js,cjs,mjs}", "tests/**/*.{js,cjs,mjs}"],
    rules: {
      "@typescript-eslint/no-require-imports": "off",
      "@typescript-eslint/no-this-alias": "off",
    },
  },
  // Known debt, tracked for the simulation-page split (plan phase 4): state set
  // synchronously inside effects and refs read during render in the simulation
  // preview page, F05ClinicalWorkspace and use-f04-patient-chat. Kept visible as
  // warnings so CI enforces every other rule; new code must not add more.
  {
    files: [
      "app/simulation/preview/page.tsx",
      "components/simulation/F05ClinicalWorkspace.tsx",
      "lib/simulation/use-f04-patient-chat.ts",
    ],
    rules: {
      "react-hooks/set-state-in-effect": "warn",
      "react-hooks/refs": "warn",
    },
  },
  // Override default ignores of eslint-config-next.
  globalIgnores([
    // Default ignores of eslint-config-next:
    ".next/**",
    "out/**",
    "build/**",
    "next-env.d.ts",
  ]),
]);

export default eslintConfig;
