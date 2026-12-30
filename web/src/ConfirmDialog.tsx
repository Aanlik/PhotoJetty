import { createContext, useCallback, useContext, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { TriangleAlert } from "lucide-react";

type Options = { action: string; danger?: boolean; title?: string };
type Confirm = (message: string, options: Options) => Promise<boolean>;
type Alert = (title: string, message: string) => Promise<void>;
type Prompt = Options & { title: string; message: string; canCancel: boolean };
type Request = Prompt & { resolve: (confirmed: boolean) => void };

const Context = createContext<{ confirm: Confirm; alert: Alert } | null>(null);

function useDialogs() {
  const dialogs = useContext(Context);
  if (!dialogs) throw new Error("ConfirmProvider is missing");
  return dialogs;
}

export function useConfirm(): Confirm { return useDialogs().confirm; }
export function useAlert(): Alert { return useDialogs().alert; }

export function ConfirmProvider({ children }: { children: ReactNode }) {
  const pending = useRef<Request | null>(null);
  const [request, setRequest] = useState<Request | null>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const initialFocus = useRef<HTMLButtonElement>(null);

  const open = useCallback((prompt: Prompt) => {
    if (pending.current) return Promise.resolve(false);
    return new Promise<boolean>((resolve) => {
      const next = { ...prompt, resolve };
      pending.current = next;
      setRequest(next);
    });
  }, []);
  const dialogs = useMemo<{ confirm: Confirm; alert: Alert }>(() => ({
    confirm: (message, options) => open({
      ...options, message, title: options.title ?? `确认${options.action}`, canCancel: true,
    }),
    alert: async (title, message) => {
      await open({ title, message, action: "知道了", canCancel: false });
    },
  }), [open]);

  useLayoutEffect(() => {
    const element = dialog.current;
    if (!request || !element) return;
    element.showModal();
    initialFocus.current?.focus();
    return () => {
      element.close();
      if (pending.current === request) {
        pending.current = null;
        request.resolve(false);
      }
    };
  }, [request]);

  function finish(confirmed: boolean) {
    const current = pending.current;
    if (!current) return;
    pending.current = null;
    dialog.current?.close();
    setRequest(null);
    current.resolve(confirmed);
  }

  return (
    <Context.Provider value={dialogs}>
      {children}
      {request && (
        <dialog
          className="app-confirm"
          ref={dialog}
          aria-labelledby="app-confirm-title"
          aria-describedby="app-confirm-message"
          onCancel={(event) => {
            event.preventDefault();
            finish(false);
          }}
        >
          <h2 id="app-confirm-title">
            {request.danger && <TriangleAlert size={19} aria-hidden="true" />}
            {request.title}
          </h2>
          <p id="app-confirm-message">{request.message}</p>
          <div className="app-confirm-actions">
            {request.canCancel && (
              <button ref={initialFocus} type="button" className="light" onClick={() => finish(false)}>取消</button>
            )}
            <button ref={request.canCancel ? undefined : initialFocus} type="button"
              className={request.danger ? "app-confirm-danger" : undefined} onClick={() => finish(true)}>
              {request.action}
            </button>
          </div>
        </dialog>
      )}
    </Context.Provider>
  );
}
