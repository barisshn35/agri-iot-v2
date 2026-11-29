import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./styles.css";
import { App } from "./App";
import { I18nProvider, detectLang } from "./i18n";
import { ThemeProvider } from "./lib/theme";
import { TimeProvider } from "./lib/time";

document.documentElement.lang = detectLang();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <I18nProvider>
      <ThemeProvider>
        <TimeProvider>
          <App />
        </TimeProvider>
      </ThemeProvider>
    </I18nProvider>
  </StrictMode>,
);
