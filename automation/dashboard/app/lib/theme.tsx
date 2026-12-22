"use client";

import { createContext, useCallback, useContext, useEffect, useState } from "react";
import { FluentProvider, webDarkTheme, webLightTheme } from "@fluentui/react-components";

type Theme = "light" | "dark";

const ThemeContext = createContext<{ theme: Theme; toggle: () => void }>({
  theme: "light",
  toggle: () => {},
});

export function useTheme() {
  return useContext(ThemeContext);
}

export function ThemeProvider({ children }: { children: React.ReactNode }) {
  const [theme, setTheme] = useState<Theme>("light");

  useEffect(() => {
    let stored;
    try { stored = window.localStorage.getItem("oh-theme"); } catch { return; }
    if (stored === "dark" || stored === "light") setTheme(stored);
  }, []);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
  }, [theme]);

  const toggle = useCallback(() => {
    setTheme((current) => {
      const next = current === "light" ? "dark" : "light";
      try { window.localStorage.setItem("oh-theme", next); } catch { /* 仍可临时切换 */ }
      return next;
    });
  }, []);

  return (
    <ThemeContext.Provider value={{ theme, toggle }}>
      <FluentProvider theme={theme === "light" ? webLightTheme : webDarkTheme} className="app-provider">
        {children}
      </FluentProvider>
    </ThemeContext.Provider>
  );
}
