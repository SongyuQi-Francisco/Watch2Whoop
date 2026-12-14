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
    "01-train-zh-light": ["train", "light", "zh"],
    "02-follow-zh-light": ["follow", "light", "zh"],
    "03-creator-zh-light": ["creator", "light", "zh"],
    "04-follow-plan-zh-light": ["followplan", "light", "zh"],
    "05-combo-zh-light": ["combo", "light", "zh"],
    "06-clip-zh-light": ["clip", "light", "zh"],
    "07-session-zh-light": ["session", "light", "zh"],
    "08-my-combo-zh-light": ["mine", "light", "zh"],
    "09-add-to-plan-zh-light": ["plan", "light", "zh"],
    "10-follow-empty-zh-light": ["empty", "light", "zh"],
    "11-creator-zh-dark": ["creator", "dark", "zh"],
    "12-combo-zh-dark": ["combo", "dark", "zh"],
    "13-follow-en-light": ["follow", "light", "en"],
    "14-creator-en-light": ["creator", "light", "en"],
    "15-combo-en-light": ["combo", "light", "en"],
  },
  import: {
    "20-follow-due-zh-light": ["followdue", "light", "zh"],
    "21-creator-import-zh-light": ["creatorimport", "light", "zh"],
    "22-add-post-zh-light": ["addpost", "light", "zh"],
    "23-reading-zh-light": ["reading", "light", "zh"],
    "24-draft-zh-light": ["draft", "light", "zh"],
    "25-creator-add-zh-light": ["creatoradd", "light", "zh"],
    "26-reminder-zh": ["reminder", "light", "zh"],
    "27-draft-zh-dark": ["draft", "dark", "zh"],
    "28-add-post-en-light": ["addpost", "light", "en"],
    "29-draft-en-light": ["draft", "light", "en"],
  },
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
