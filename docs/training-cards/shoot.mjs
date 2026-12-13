// Pictures of the prototype (prototype.html) for docs/images/training-cards/.
//   npm i playwright-core            (and a Chromium: `npx playwright install chromium`, or CHROMIUM_PATH=/path/to/chrome)
//   node docs/training-cards/shoot.mjs [set]        set = cards (default) | import | all
import { chromium } from "playwright-core";
import { fileURLToPath, pathToFileURL } from "node:url";
import path from "node:path";

const here = path.dirname(fileURLToPath(import.meta.url));
const out = path.join(here, "..", "images", "training-cards");
const page = pathToFileURL(path.join(here, "prototype.html")).href;

// name: [screen, theme, lang]
const SETS = {
  cards: {
    "01-library-door-zh-light": ["library", "light", "zh"],
    "02-cards-zh-light": ["cards", "light", "zh"],
    "03-card-zh-light": ["card", "light", "zh"],
    "04-add-to-plan-zh-light": ["plan", "light", "zh"],
    "05-cards-empty-zh-light": ["empty", "light", "zh"],
    "06-card-zh-dark": ["card", "dark", "zh"],
    "07-cards-en-light": ["cards", "light", "en"],
    "08-card-en-light": ["card", "light", "en"],
    "09-card-end-zh-light": ["cardend", "light", "zh"],
  },
  import: {},
};

const which = process.argv[2] || "cards";
const shots = which === "all" ? Object.assign({}, ...Object.values(SETS)) : SETS[which];
if (!shots) throw new Error(`unknown set ${which}`);

const browser = await chromium.launch(process.env.CHROMIUM_PATH
  ? { executablePath: process.env.CHROMIUM_PATH, args: ["--no-sandbox"] } : {});
const tab = await browser.newPage({ viewport: { width: 441, height: 900 }, deviceScaleFactor: 2 });
const errors = [];
tab.on("pageerror", e => errors.push(String(e)));
for (const [name, [s, theme, lang]] of Object.entries(shots)) {
  await tab.goto(`${page}?s=${s}&theme=${theme}&lang=${lang}`);
  await tab.locator("#phone").screenshot({ path: path.join(out, `${name}.png`) });
  console.log(name);
}
await browser.close();
if (errors.length) { console.error(errors); process.exit(1); }
