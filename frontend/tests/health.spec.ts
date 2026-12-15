import { expect, test } from "@playwright/test";
import { preview } from "vite";

test.use({ channel: "chrome" });

let server: Awaited<ReturnType<typeof preview>>;
let origin: string;
let openStream: (() => void) | undefined;
let sendMessage: () => void;

test.beforeEach(async () => {
  openStream = undefined;
  server = await preview({
    preview: { host: "127.0.0.1", port: 0 },
    plugins: [
      {
        name: "test-events",
        configurePreviewServer({ middlewares }) {
          middlewares.use("/api/events", (_request, response) => {
            response.writeHead(200, { "Content-Type": "text/event-stream" });
            sendMessage = () =>
              response.write('data: {"code":"installation.snapshot"}\n\n');
            openStream = () => response.flushHeaders();
          });
        },
      },
    ],
  });
  const address = server.httpServer.address();
  if (!address || typeof address === "string") throw new Error("Нет порта");
  origin = `http://127.0.0.1:${address.port}`;
});

test.afterEach(async ({ page }) => {
  await page.close();
  await server?.close();
});

for (const [status, code] of [
  [200, null],
  [200, " "],
  [200, "installation.unavailable"],
  [200, "installation.snapshot"],
  [503, "installation.unavailable"],
  [503, "future.code"],
] as const) {
  test(`HTTP ${status}, code=${JSON.stringify(code)} и два true не подтверждают готовность`, async ({
    page,
  }) => {
    await page.route("**/api/health", (route) =>
      route.fulfill({ status, json: { code, postgres: true, git: true } }),
    );
    await page.goto(origin);
    await expect(
      page.getByText("Не удалось получить данные от API."),
    ).toBeVisible();
    await expect(page.getByText("Нет данных")).toHaveCount(2);
  });
}

test("неизвестный код учитывает класс HTTP", async ({ page }) => {
  let ready = true;
  await page.route("**/api/health", (route) =>
    route.fulfill({
      status: ready ? 200 : 503,
      json: { code: "future.code", postgres: ready, git: true },
    }),
  );
  await page.goto(origin);
  await expect(page.getByText("Доступен", { exact: true })).toHaveCount(2);
  ready = false;
  await page.getByRole("button", { name: "Проверить снова" }).click();
  await expect(page.getByText("Недоступен", { exact: true })).toBeVisible();
});

test("message обновляет компоненты без перезагрузки страницы", async ({
  page,
}) => {
  let ready = true;
  let navigations = 0;
  page.on("framenavigated", () => navigations++);
  await page.route("**/api/health", (route) => {
    return route.fulfill({
      status: ready ? 200 : 503,
      json: {
        code: ready ? "installation.ready" : "installation.unavailable",
        postgres: ready,
        git: true,
      },
    });
  });
  await page.goto(origin);
  await expect.poll(() => openStream).toBeDefined();
  await expect(
    page.getByText("Все компоненты доступны.", { exact: true }),
  ).toBeVisible();
  const recheck = page.waitForResponse("**/api/health");
  openStream?.();
  await recheck;
  ready = false;
  sendMessage?.();
  await expect(page.getByText("Недоступен", { exact: true })).toBeVisible();
  await expect(page.getByText("Доступен", { exact: true })).toBeVisible();
  expect(navigations).toBe(1);
});
