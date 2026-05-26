import type { Config } from "tailwindcss";

// Warm, editorial cream palette. Magazine-quality. No "AI dark mode".
const config: Config = {
  content: [
    "./app/**/*.{ts,tsx}",
    "./components/**/*.{ts,tsx}",
    "./lib/**/*.{ts,tsx}",
  ],
  theme: {
    extend: {
      colors: {
        // Page surfaces — warm cream
        canvas:   "#FAF8F4",   // page bg
        paper:    "#FFFFFF",   // cards
        border:   "#E0D5C5",   // hairline border (0.5px)
        soft:     "#F0EAE0",   // muted fills (chart gridline, bar track)
        chip:     "#EDE5D8",   // tag / pill bg
        chip2:    "#F5EDE0",
        // Brand sand ramps
        sand: {
          50:  "#FAF8F4",
          100: "#F5EDE0",
          200: "#EDE5D8",
          300: "#E8DCC8",
          400: "#D4C4A8",
          500: "#C4956A",
          600: "#A87850",
          700: "#8B6344",
          800: "#6B4A30",
          900: "#3D2E1E",
        },
        // Semantic accents (muted, never neon)
        ok:    "#6B8F5E",
        info:  "#5B8FA8",
        warn: {
          DEFAULT: "#C4956A",
          ink:     "#8B6344",
          bg:      "#F5EDE0",
        },
        bad: {
          DEFAULT: "#B05A54",
          ink:     "#8B3A36",
          bg:      "#F0E2E2",
        },
        good: {
          DEFAULT: "#6B8F5E",
          ink:     "#4A7040",
          bg:      "#E5EEE2",
        },
        cool: {
          DEFAULT: "#5B8FA8",
          ink:     "#2D6080",
          bg:      "#E0EBF0",
        },
        // Type
        ink:    "#3D2E1E",
        muted:  "#7A6652",
        faint:  "#9A856E",
      },
      fontFamily: {
        sans: [
          "Inter",
          "ui-sans-serif",
          "system-ui",
          "-apple-system",
          "Segoe UI",
          "sans-serif",
        ],
      },
      borderRadius: {
        DEFAULT: "8px",
        lg: "12px",
      },
      boxShadow: {
        card: "0 1px 0 rgba(61,46,30,0.02)",
      },
      fontSize: {
        "2xs": ["10px", "14px"],
      },
      keyframes: {
        "fade-in": {
          "0%": { opacity: "0", transform: "translateY(2px)" },
          "100%": { opacity: "1", transform: "translateY(0)" },
        },
      },
      animation: {
        "fade-in": "fade-in 0.25s ease-out",
      },
    },
  },
  plugins: [],
};
export default config;
