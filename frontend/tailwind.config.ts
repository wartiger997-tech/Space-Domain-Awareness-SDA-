import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        space: {
          950: "#030712",
          900: "#0b1120",
          800: "#111827",
          700: "#1e293b",
        },
        nominal: "#22c55e",
        caution: "#f59e0b",
        critical: "#ef4444",
      },
      fontFamily: {
        mono: ["ui-monospace", "SFMono-Regular", "Menlo", "monospace"],
      },
    },
  },
  plugins: [],
};

export default config;