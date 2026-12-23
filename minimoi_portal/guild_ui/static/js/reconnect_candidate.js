/**
 * Per-window stream binding. Stale events cannot apply after the selected
 * chat or turn changes. Requests are not replayed. Nothing is stored.
 */
export function createBinder() {
  let bound = null;
  const dispatched = new Set();
  return {
    bind(requestId, conversationId) {
      if (!requestId) return false;
      if (dispatched.has(requestId)) return false;
      dispatched.add(requestId);
      bound = { requestId, conversationId };
      return true;
    },
    applies(requestId, conversationId) {
      return Boolean(
        bound
        && bound.requestId === requestId
        && bound.conversationId === conversationId
        && conversationId != null
      );
    },
    refusedBeforeDispatch(requestId) {
      dispatched.delete(requestId);
      if (bound?.requestId === requestId) bound = null;
    },
    current() { return bound; },
    clear(requestId) {
      if (bound && bound.requestId === requestId) bound = null;
    },
  };
}
