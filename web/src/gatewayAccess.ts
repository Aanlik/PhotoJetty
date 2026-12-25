// A rejected desktop session must be reopened, never resumed with old drafts.
const session = new AbortController();
export const gatewaySignal = session.signal;

export function rejectGatewayAccess(response: Response, expectedType: string) {
  if (import.meta.env.MODE !== "gateway") return;
  if (response.status === 401 || response.status === 403)
    session.abort("请使用飞牛管理员账号重新打开应用。");
  else if (response.ok && !response.headers.get("content-type")?.startsWith(expectedType))
    session.abort("飞牛登录已失效，请重新登录后打开应用。");
}
