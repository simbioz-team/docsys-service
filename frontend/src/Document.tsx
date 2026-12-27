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

async function read(id: string, signal: AbortSignal): Promise<Revision | "missing"> {
  const response = await fetch(`/api/documents/${id}`, {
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

function useDocument(id: string) {
  const client = useQueryClient();
  const [view, setView] = useState<View>("loading");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (!uuid.test(id)) {
      setView("invalid");
      return;
    }
    const queryKey = ["document", id];
    const session = new BroadcastChannel("docsys:auth");
    let stream: EventSource | undefined;
    let suspended = false;
    let generation = 0;

    function clear() {
      generation++;
      // removeQueries отменяет fetch. Номер защищает и от уже готового ответа.
      client.removeQueries({ queryKey });
    }

    function close() {
      stream?.close();
      stream = undefined;
      clear();
    }

    async function refresh() {
      clear();
      const current = generation;
      setView("loading");
      try {
        const result = await client.fetchQuery({
          queryKey,
          queryFn: ({ signal }) => read(id, signal),
          retry: false,
          networkMode: "always",
        });
        if (current !== generation) return;
        if (result === "missing") close();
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
  }, [client, id, attempt]);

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
      if (
        result.status !== 200 ||
        (await result.json())?.code !== "auth.signed_in"
      ) {
        throw new Error();
      }
      // Cookie изменилась во всех вкладках. Не передаём ни её, ни логин.
      const session = new BroadcastChannel("docsys:auth");
      session.postMessage("auth.signed_in");
      session.close();
    } catch {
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
  const { view, retry } = useDocument(id);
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
