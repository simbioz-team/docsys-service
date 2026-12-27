import {
  QueryClient,
  QueryClientProvider,
  useQuery,
} from "@tanstack/react-query";
import { useEffect } from "react";
import { createRoot } from "react-dom/client";
import { Document } from "./Document";
import "./style.css";

const client = new QueryClient();
const queryKey = ["health"];

async function readHealth({ signal }: { signal: AbortSignal }) {
  const response = await fetch("/api/health", {
    cache: "no-store",
    signal: AbortSignal.any([signal, AbortSignal.timeout(10000)]),
  });
  if (response.status !== 200 && response.status !== 503) {
    throw new Error(`HTTP ${response.status}`);
  }
  const data: unknown = await response.json();
  if (
    !data ||
    typeof data !== "object" ||
    !("code" in data) ||
    typeof data.code !== "string" ||
    !data.code.trim() ||
    !("postgres" in data) ||
    typeof data.postgres !== "boolean" ||
    !("git" in data) ||
    typeof data.git !== "boolean"
  ) {
    throw new Error("Неверный ответ API");
  }
  const ready = response.status === 200;
  if (
    ready !== (data.postgres && data.git) ||
    (data.code === "installation.ready" && !ready) ||
    (data.code === "installation.unavailable" && ready) ||
    data.code === "installation.snapshot"
  ) {
    throw new Error("Состояние компонентов не согласуется с ответом API");
  }
  return { postgres: data.postgres, git: data.git };
}

async function refresh() {
  // Событие может прийти ещё до завершения первого запроса.
  await client.cancelQueries({ queryKey });
  await client.invalidateQueries({ queryKey });
}

function ComponentStatus({
  name,
  available,
}: {
  name: string;
  available?: boolean;
}) {
  return (
    <div>
      <dt>{name}</dt>
      <dd data-available={available}>
        {available === undefined
          ? "Нет данных"
          : available
            ? "Доступен"
            : "Недоступен"}
      </dd>
    </div>
  );
}

function Installation() {
  const query = useQuery({
    queryKey,
    queryFn: readHealth,
    retry: false,
    networkMode: "always",
  });
  useEffect(() => {
    const events = new EventSource("/api/events");
    events.onopen = refresh;
    events.onmessage = refresh;
    events.onerror = () => {
      if (!client.isFetching({ queryKey })) void refresh();
    };
    return () => events.close();
  }, []);

  const health = query.isSuccess && !query.isFetching ? query.data : undefined;
  return (
    <main>
      <strong>Docsys</strong>
      <h1>Состояние установки</h1>
      <section aria-live="polite">
        <p>
          {query.isFetching
            ? "Проверяем компоненты…"
            : !health
              ? "Не удалось получить данные от API."
              : health.postgres && health.git
                ? "Все компоненты доступны."
                : "Не все компоненты доступны."}
        </p>
        <dl>
          <ComponentStatus name="PostgreSQL" available={health?.postgres} />
          <ComponentStatus name="Git" available={health?.git} />
        </dl>
      </section>
      <button type="button" disabled={query.isFetching} onClick={refresh}>
        Проверить снова
      </button>
    </main>
  );
}

const root = document.getElementById("root");
if (!root) throw new Error("Не найден корневой элемент");
const documentId = new URLSearchParams(location.search).get("document_id");
if (documentId !== null) document.title = "Документ — Docsys";
createRoot(root).render(
  <QueryClientProvider client={client}>
    {documentId === null ? <Installation /> : <Document id={documentId.toLowerCase()} />}
  </QueryClientProvider>,
);
