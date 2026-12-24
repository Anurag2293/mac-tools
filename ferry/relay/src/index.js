// Ferry's relay: joins the Mac's and the phone's outgoing WebSockets and passes messages between
// them. Payloads are end-to-end encrypted by the two ends; nothing is stored here.
import { DurableObject } from "cloudflare:workers";

const ROLES = ["mac", "phone"];

async function sameSecret(a, b) {
  const enc = new TextEncoder();
  const [x, y] = await Promise.all([a, b].map((s) => crypto.subtle.digest("SHA-256", enc.encode(s))));
  return crypto.subtle.timingSafeEqual(x, y);
}

export default {
  async fetch(req, env) {
    const role = new URL(req.url).pathname.slice(1);
    const auth = req.headers.get("Authorization") ?? "";
    if (!env.RELAY_TOKEN || !(await sameSecret(auth, `Bearer ${env.RELAY_TOKEN}`)))
      return new Response("unauthorized\n", { status: 401 });
    if (!ROLES.includes(role)) return new Response("not found\n", { status: 404 });
    if (req.headers.get("Upgrade")?.toLowerCase() !== "websocket")
      return new Response("expected a websocket\n", { status: 426 });
    return env.ROOM.get(env.ROOM.idFromName("ferry")).fetch(req);
  },
};

export class Room extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    // Answered by the platform without waking this object.
    ctx.setWebSocketAutoResponse(new WebSocketRequestResponsePair("ping", "pong"));
  }

  live(role) {
    return this.ctx.getWebSockets(role).filter((ws) => ws.readyState === WebSocket.OPEN);
  }

  async fetch(req) {
    const role = new URL(req.url).pathname.slice(1);
    for (const old of this.live(role)) old.close(4000, "replaced");
    const [client, server] = Object.values(new WebSocketPair());
    this.ctx.acceptWebSocket(server, [role]);
    const peer = this.live(ROLES.find((r) => r !== role))[0];
    if (peer) {
      // Both ends start a fresh encrypted session whenever either one reconnects.
      server.send("up");
      peer.send("up");
    }
    return new Response(null, { status: 101, webSocket: client });
  }

  other(ws) {
    const [role] = this.ctx.getTags(ws);
    return [role, ROLES.find((r) => r !== role)];
  }

  webSocketMessage(ws, msg) {
    const [role, peerRole] = this.other(ws);
    if (typeof msg === "string" || this.live(role)[0] !== ws) return;
    for (const p of this.live(peerRole)) p.send(msg);
  }

  gone(ws) {
    const [role, peerRole] = this.other(ws);
    if (this.live(role).some((s) => s !== ws)) return; // already replaced by a newer socket
    for (const p of this.live(peerRole)) p.send("down");
  }

  webSocketClose(ws, code) {
    this.gone(ws);
    try { ws.close(code === 1005 || code === 1006 ? 1000 : code); } catch {}
  }

  webSocketError(ws) { this.gone(ws); }
}
