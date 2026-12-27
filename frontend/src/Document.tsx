import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { flushSync } from "react-dom";

const uuid = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/;
const messages = {
  loading: "Проверяем доступ…",
  invalid: "Проверьте ссылку на документ.",
  offline: "Нет сети. Проверим доступ, когда связь восстановится.",
  reconnecting: "Связь прервалась. Подключаемся снова…",
  missing: "Документ недоступен.",
  failed: "Не удалось прочитать документ.",
};
type Revision = { revision_id: string; source: string };
type View = keyof typeof messages | Revision;

async function read(id: string, section: string | null, signal: AbortSignal): Promise<Revision | "missing"> {
  const query = section === null ? "" : `?${new URLSearchParams({ section_id: section })}`;
  const response = await fetch(`/api/documents/${id}${query}`, {
    cache: "no-store",
    signal: AbortSignal.any([signal, AbortSignal.timeout(10000)]),
  });
  if ([401, 403, 404].includes(response.status)) return "missing";
  if (response.status !== 200) throw new Error(messages.failed);
  const data = await response.json();
  if (
    data?.code !== "auth.document_read" ||
    data.document_id !== id ||
    typeof data.revision_id !== "string" ||
    !uuid.test(data.revision_id) ||
    typeof data.source !== "string"
  ) {
    throw new Error(messages.failed);
  }
  return { revision_id: data.revision_id, source: data.source };
}

function useDocument(id: string, section: string | null) {
  const client = useQueryClient();
  const [view, setView] = useState<View>("loading");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (!uuid.test(id)) {
      setView("invalid");
      return;
    }
    const queryKey = ["document", id, section];
    const session = new BroadcastChannel("docsys:auth");
    let stream: EventSource | undefined;
    let release: (() => void) | undefined;
    let timer: number | undefined;
    let suspended = false;
    let generation = 0;

    function clear() {
      generation++;
      // removeQueries отменяет fetch. Номер защищает и от уже готового ответа.
      client.removeQueries({ queryKey });
    }

    function close() {
      window.clearTimeout(timer);
      release?.();
      release = undefined;
      stream?.close();
      stream = undefined;
      clear();
    }

    async function refresh(poll = false) {
      clear();
      const current = generation;
      if (!poll) setView("loading");
      try {
        const result = await client.fetchQuery({
          queryKey,
          queryFn: ({ signal }) => read(id, section, signal),
          retry: false,
          networkMode: "always",
        });
        if (current !== generation) return;
        if (result === "missing") close();
        else if (poll) timer = window.setTimeout(() => refresh(true), 1500);
        setView(result);
      } catch {
        if (current !== generation) return;
        close();
        setView("failed");
      }
    }

    function connect() {
      if (suspended) return;
      close();
      if (!navigator.onLine) {
        setView("offline");
        return;
      }
      setView("loading");
      void subscribe(generation);
    }

    // У HTTP/1.1 в Chrome шесть соединений на origin. Оставляем два
    // для REST и навигации. Остальные вкладки перепроверяют доступ по REST.
    async function subscribe(current: number) {
      if (navigator.locks) {
        for (let slot = 0; slot < 4; slot++) {
          if (current !== generation) return;
          let acquired = false;
          try {
            await navigator.locks.request(`docsys:sse:${slot}`, { ifAvailable: true }, (lock) => {
              if (!lock || current !== generation) return;
              acquired = true;
              return new Promise<void>((resolve) => {
                release = resolve;
                openStream();
              });
            });
          } catch {
            break;
          }
          if (acquired) return;
        }
      }
      if (current === generation) void refresh(true);
    }

    function openStream() {
      const events = new EventSource(`/api/documents/${id}/events`);
      stream = events;
      // При каждом подключении сервер сначала присылает snapshot.
      // До него не показываем даже ранее разрешённую редакцию.
      events.onmessage = ({ data }) => {
        if (events !== stream) return;
        let code;
        try {
          code = JSON.parse(data)?.code;
        } catch {
          close();
          setView("failed");
          return;
        }
        if (code === "auth.document_reset") flushSync(connect);
        else void refresh();
      };
      events.onerror = () => {
        if (events !== stream) return;
        if (events.readyState === EventSource.CLOSED) {
          // EventSource не раскрывает HTTP-статус, в том числе общий 404.
          close();
          flushSync(() => setView("missing"));
        } else {
          clear();
          flushSync(() => setView("reconnecting"));
        }
      };
    }

    function offline() {
      close();
      flushSync(() => setView("offline"));
    }
    function hide() {
      suspended = true;
      close();
      // Браузер может заморозить DOM сразу по возврате из pagehide.
      flushSync(() => setView("loading"));
    }
    function show(event: PageTransitionEvent) {
      if (!event.persisted) return;
      suspended = false;
      connect();
    }
    session.onmessage = () => flushSync(connect);
    window.addEventListener("offline", offline);
    window.addEventListener("online", connect);
    window.addEventListener("pagehide", hide);
    window.addEventListener("pageshow", show);
    connect();
    return () => {
      session.close();
      window.removeEventListener("offline", offline);
      window.removeEventListener("online", connect);
      window.removeEventListener("pagehide", hide);
      window.removeEventListener("pageshow", show);
      close();
    };
  }, [client, id, section, attempt]);

  return { view, retry: () => setAttempt((value) => value + 1) };
}

function Login() {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending) return;
    const fields = new FormData(event.currentTarget);
    const controller = new AbortController();
    request.current = controller;
    setPending(true);
    setError("");
    try {
      const result = await fetch("/api/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          login: fields.get("login"),
          password: fields.get("password"),
        }),
        cache: "no-store",
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(10000)]),
      });
      if (result.status === 401) {
        setError("Проверьте логин и пароль.");
        return;
      }
      // Set-Cookie уже применён на этапе заголовков. Даже при обрыве
      // тела ответа права определит новое подключение с текущей cookie.
      if (result.status !== 200) throw new Error();
      const session = new BroadcastChannel("docsys:auth");
      session.postMessage("revalidate");
      session.close();
    } catch {
      // Сетевой сбой возможен и между применением cookie и возвратом fetch.
      const session = new BroadcastChannel("docsys:auth");
      session.postMessage("uncertain");
      session.close();
      setError("Не удалось войти. Попробуйте ещё раз.");
    } finally {
      setPending(false);
    }
  }

  return (
    <form onSubmit={submit} method="post">
      <h2>Вход в Docsys</h2>
      <label>
        Логин
        <input name="login" autoComplete="username" required />
      </label>
      <label>
        Пароль
        <input name="password" type="password" autoComplete="current-password" required />
      </label>
      {error && <span role="alert">{error}</span>}
      <button disabled={pending}>{pending ? "Входим…" : "Войти"}</button>
    </form>
  );
}

export function Document({ id }: { id: string }) {
  const section = new URLSearchParams(location.search).get("section_id");
  const { view, retry } = useDocument(id, section);
  return (
    <main className="document">
      <strong>Docsys</strong>
      <h1>Документ</h1>
      <p role="status">
        {typeof view === "string" ? messages[view] : "Действующая редакция"}
      </p>
      {typeof view !== "string" && (
        <article>
          <header>
            ID редакции <code>{view.revision_id}</code>
          </header>
          <pre>{view.source}</pre>
        </article>
      )}
      {view === "missing" && (
        <>
          <p>Проверьте ссылку или войдите с учётной записью, у которой есть доступ.</p>
          <Login />
        </>
      )}
      {(view === "missing" || view === "failed" || view === "reconnecting") && (
        <button type="button" onClick={retry}>Проверить снова</button>
      )}
    </main>
  );
}
