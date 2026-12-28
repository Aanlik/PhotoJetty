import { createContext, useCallback, useContext, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { TriangleAlert } from "lucide-react";

type Options = { action: string; danger?: boolean };
type Confirm = (message: string, options: Options) => Promise<boolean>;
type Request = Options & { message: string; resolve: (confirmed: boolean) => void };

const Context = createContext<Confirm | null>(null);

export function useConfirm(): Confirm {
  const confirm = useContext(Context);
  if (!confirm) throw new Error("ConfirmProvider is missing");
  return confirm;
}

export function ConfirmProvider({ children }: { children: ReactNode }) {
  const pending = useRef<Request | null>(null);
  const [request, setRequest] = useState<Request | null>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const cancel = useRef<HTMLButtonElement>(null);

  const confirm = useCallback<Confirm>((message, options) => {
    if (pending.current) return Promise.resolve(false);
    return new Promise((resolve) => {
      const next = { message, ...options, resolve };
      pending.current = next;
      setRequest(next);
    });
  }, []);

  useLayoutEffect(() => {
    const element = dialog.current;
    if (!request || !element) return;
    element.showModal();
    cancel.current?.focus();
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
    <Context.Provider value={confirm}>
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
            确认{request.action}
          </h2>
          <p id="app-confirm-message">{request.message}</p>
          <div className="app-confirm-actions">
            <button ref={cancel} type="button" className="light" onClick={() => finish(false)}>取消</button>
            <button type="button" className={request.danger ? "app-confirm-danger" : undefined} onClick={() => finish(true)}>
              {request.action}
            </button>
          </div>
        </dialog>
      )}
    </Context.Provider>
  );
}
