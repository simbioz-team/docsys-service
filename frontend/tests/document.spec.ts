import { expect, test, type Page } from "@playwright/test";
import { preview } from "vite";

test.use({ channel: "chrome" });

const id = "ddd9f35c-49dd-4bfc-a18e-c8c941fb2793";
const path = `/api/documents/${id}`;
const link = `/?document_id=${id}`;
const a = {
  code: "auth.document_read",
  document_id: id,
  link,
  revision_id: "a7ca62fc-cc49-4453-a210-368f2f25b97e",
  source: `<!-- section: part -->\r\n# А\r\n<img src=x onerror=alert(1)>\r\n\t${"я".repeat(90)}  \r\n`,
  sections: [],
};
const b = {
  ...a,
  revision_id: "bbb357fc-c068-452e-978b-b49a14d386b3",
  source: "# Б\nНовая редакция\n",
};
const missing = { code: "auth.document_missing" };

let server: Awaited<ReturnType<typeof preview>>;
let origin: string;
let allowed: boolean;
let active: typeof a;
let streams: number;
let snapshot: () => void;
let reset: () => void;
let disconnect: () => void;

test.beforeEach(async () => {
  allowed = true;
  active = a;
  streams = 0;
  server = await preview({
    preview: { host: "127.0.0.1", port: 0 },
    plugins: [{
      name: "document-api",
      configurePreviewServer({ middlewares }) {
        middlewares.use((request, response, next) => {
          const events = request.url === `${path}/events`;
          if (!events && request.url !== path) return next();
          if (events) streams++;
          response.setHeader("Cache-Control", "no-store");
          if (!allowed || !events) {
            response.writeHead(allowed ? 200 : 404, { "Content-Type": "application/json" });
            response.end(JSON.stringify(allowed ? active : missing));
            return;
          }
          response.writeHead(200, { "Content-Type": "text/event-stream" });
          response.write("retry: 150\n\n");
          snapshot = () => response.write('data: {"code":"auth.document_snapshot"}\n\n');
          reset = () => response.write('data: {"code":"auth.document_reset"}\n\n');
          disconnect = () => response.end();
          snapshot();
        });
      },
    }],
  });
  const address = server.httpServer.address();
  if (!address || typeof address === "string") throw new Error("Нет порта");
  origin = `http://127.0.0.1:${address.port}`;
});

test.afterEach(async ({ page }) => {
  await page.close();
  await server?.close();
});

async function shows(page: Page, revision: typeof a) {
  await expect(page.getByText(revision.revision_id, { exact: true })).toBeVisible();
  expect(await page.locator("pre").textContent()).toBe(revision.source);
  await expect(page.locator("pre *")).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
}

async function cleared(page: Page) {
  await expect(page.locator("pre")).toHaveCount(0);
  for (const value of [a.revision_id, b.revision_id, "# А", "# Б"]) {
    await expect(page.locator("body")).not.toContainText(value);
  }
}

test("одна ссылка: А, А при черновике Б, затем Б по SSE без разметки HTML", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 640 });
  await page.goto(origin + link);
  await shows(page, a);
  await page.reload();
  await shows(page, a);
  active = b;
  snapshot();
  await shows(page, b);
  await expect(page).toHaveURL(origin + link);
});

test("одинаковый отказ, вход с клавиатуры и повторное чтение с HttpOnly cookie", async ({ page }) => {
  allowed = false;
  await page.setViewportSize({ width: 360, height: 640 });
  await page.route("**/api/login", async (route) => {
    const request = route.request();
    expect(request.method()).toBe("POST");
    const { login, password } = request.postDataJSON();
    allowed = login === "reader" && password === "correct";
    await route.fulfill(allowed ? {
      headers: { "Set-Cookie": "auth_session=test; Path=/; HttpOnly; SameSite=Strict" },
      json: { code: "auth.signed_in" },
    } : {
      status: 401, json: { code: "auth.denied", detail: a.source },
    });
  });
  await page.goto(origin + link);
  await expect(page.getByText("Документ недоступен.")).toBeVisible();
  await cleared(page);
  const login = page.getByLabel("Логин");
  const password = page.getByLabel("Пароль");
  await login.focus();
  await page.keyboard.type("reader");
  await page.keyboard.press("Tab");
  await expect(password).toBeFocused();
  await expect(password).toHaveAttribute("type", "password");
  await page.keyboard.type("wrong");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("alert")).toContainText("Проверьте логин и пароль");
  await cleared(page);
  await password.fill("correct");
  const stream = page.waitForRequest(origin + path + "/events");
  const read = page.waitForRequest(origin + path);
  await password.press("Enter");
  await shows(page, a);
  for (const request of [await stream, await read]) {
    expect(await request.headerValue("cookie")).toContain("auth_session=test");
  }
  await expect(page).toHaveURL(origin + link);
  expect(await page.evaluate(() => document.cookie)).toBe("");
});

test("ссылка на раздел запрашивает только его и подразделы", async ({ page }) => {
  const section = { ...a, source: "# Раздел\n## Подраздел\nТекст" };
  await page.route(origin + path + "?section_id=part", route => route.fulfill({ json: section }));
  await page.goto(origin + link + "&section_id=part");
  await shows(page, section);
  await expect(page.locator("body")).not.toContainText("# А");
});

test("шесть вкладок читают документ и очищают его при отзыве", async ({page}) => {
  const tabs = [page];
  try {
    for (let i = 0; i < 6; i++) {
      if (i) tabs.push(await page.context().newPage());
      await tabs[i].goto(origin + link);
      await shows(tabs[i], a);
    }
    allowed = false;
    await cleared(tabs[5]);
  } finally {
    await Promise.all(tabs.slice(1).map(tab => tab.close()));
  }
});

for (const broken of [false, true]) {
test(`смена учётной записи закрывает старую подписку, повреждённое тело: ${broken}`, async ({ page }) => {
  await page.goto(origin + link);
  await shows(page, a);
  const other = await page.context().newPage();
  allowed = false;
  await other.route("**/api/login", (route) =>
    route.fulfill({
      headers: { "Set-Cookie": "auth_session=other; Path=/; HttpOnly" },
      body: broken ? '{"code":' : JSON.stringify({ code: "auth.signed_in" }),
    }),
  );
  await other.goto(origin + link);
  await other.getByLabel("Логин").fill("other");
  await other.getByLabel("Пароль").fill("password");
  await other.getByRole("button", { name: "Войти" }).click();
  await expect(page.getByText("Документ недоступен.")).toBeVisible();
  await cleared(page);
  await other.close();
});
}

test("reset очищает открытую редакцию, даже если поток ещё не закрылся", async ({ page }) => {
  await page.goto(origin + link);
  await shows(page, a);
  allowed = false;
  reset();
  await expect(page.getByText("Документ недоступен.")).toBeVisible();
  await cleared(page);
});

test("reset обрывает чтение: опоздавший ответ не возвращает текст после отказа", async ({ page }) => {
  // Задерживаем разбор уже полученного тела: одной отмены сети недостаточно.
  await page.addInitScript(() => {
    const fetch = window.fetch;
    let signal: AbortSignal | null | undefined;
    window.fetch = (input, init) => {
      signal = init?.signal;
      return fetch(input, init);
    };
    const json = Response.prototype.json;
    Response.prototype.json = async function () {
      const data = await json.call(this);
      if (data.source?.startsWith("# Б")) {
        signal?.addEventListener("abort", () => { document.body.dataset.aborted = "true"; });
        await new Promise<void>((resolve) => {
          window.addEventListener("release", () => resolve(), { once: true });
          document.body.dataset.pending = "true";
        });
        delete document.body.dataset.pending;
      }
      return data;
    };
  });
  await page.goto(origin + link);
  await shows(page, a);
  active = b;
  snapshot();
  await expect(page.locator("body")).toHaveAttribute("data-pending", "true");
  allowed = false;
  reset();
  await expect(page.getByText("Документ недоступен.")).toBeVisible();
  await expect(page.locator("body")).toHaveAttribute("data-aborted", "true");
  await cleared(page);
  await page.evaluate(async () => {
    window.dispatchEvent(new Event("release"));
    await new Promise(requestAnimationFrame);
    await new Promise(requestAnimationFrame);
  });
  await expect(page.locator("body")).not.toHaveAttribute("data-pending");
  await cleared(page);
  await page.getByRole("button", { name: "Проверить снова" }).click();
  await expect.poll(() => streams).toBeGreaterThanOrEqual(3);
  await expect(page.getByText("Документ недоступен.")).toBeVisible();
  await cleared(page);
});

test("обрыв SSE скрывает текст до повторной проверки, затем приходит новая редакция", async ({ page }) => {
  await page.goto(origin + link);
  await shows(page, a);
  active = b;
  let release!: () => void;
  const blocked = new Promise<void>((resolve) => { release = resolve; });
  await page.route(origin + path, async (route) => {
    await blocked;
    await route.continue();
  });
  const reread = page.waitForRequest(origin + path);
  disconnect();
  await reread;
  await cleared(page);
  release();
  await shows(page, b);
});

test("отзыв во время offline: при восстановлении связи кеш не виден", async ({ page }) => {
  await page.goto(origin + link);
  await shows(page, a);
  await page.context().setOffline(true);
  await cleared(page);
  allowed = false;
  await page.context().setOffline(false);
  await expect(page.getByText("Документ недоступен.")).toBeVisible();
  await cleared(page);
});

test("перед BFCache DOM очищается синхронно, pageshow заново проверяет права", async ({ page }) => {
  await page.goto(origin + link);
  await shows(page, a);
  allowed = false;
  const saved = await page.evaluate(() => {
    window.dispatchEvent(new PageTransitionEvent("pagehide", { persisted: true }));
    return document.body.textContent;
  });
  expect(saved).not.toContain(a.source);
  expect(saved).not.toContain(a.revision_id);
  await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true })));
  await expect(page.getByText("Документ недоступен.")).toBeVisible();
  await cleared(page);
});

test("отказ REST после snapshot не раскрывает детали и закрывает документ", async ({ page }) => {
  await page.goto(origin + link);
  await shows(page, a);
  await page.route(origin + path, (route) =>
    route.fulfill({ status: 404, json: { ...missing, detail: b.source } }),
  );
  snapshot();
  await expect(page.getByText("Документ недоступен.")).toBeVisible();
  await cleared(page);
});

test("чужой ID в ответе не открывает текст", async ({ page }) => {
  await page.route(origin + path, (route) =>
    route.fulfill({ json: { ...a, document_id: b.revision_id } }),
  );
  await page.goto(origin + link);
  await expect(page.getByText("Не удалось прочитать документ.")).toBeVisible();
  await cleared(page);
});

test("некорректная ссылка не превращается в запрос к API", async ({ page }) => {
  const requests: string[] = [];
  page.on("request", (request) => {
    if (request.url().includes("/api/")) requests.push(request.url());
  });
  await page.goto(`${origin}/?document_id=..%2Fhealth`);
  await expect(page.getByText("Проверьте ссылку на документ.")).toBeVisible();
  expect(requests).toEqual([]);
});
