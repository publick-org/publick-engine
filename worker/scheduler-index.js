// The Worker that starts the network's daily runs on time and checks that they
// finish. The logic is in scheduler.js: this module may export only the
// handler, since Workers treat any other export as an entry point.
import { sendQueued } from "./digest.js";
import { onSchedule } from "./scheduler.js";

export default {
  // Awaited, not left to waitUntil, so a failure marks the Cron Trigger's run as failed in the logs.
  async scheduled(controller, env) {
    await onSchedule(controller, env);
  },
  // The weekly digest's queue (digest.js sendQueued): each message a town to send.
  async queue(batch, env) {
    await sendQueued(batch, env);
  },
};
