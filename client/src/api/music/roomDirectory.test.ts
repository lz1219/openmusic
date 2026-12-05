import assert from 'node:assert/strict';
import test from 'node:test';
import type { RoomSummary } from '../../types';

Object.assign(globalThis, { __APP_VERSION_NOTES__: [] });
const { forgetAccountAccess } = await import('../../lib/accountAccessSession');
const { consumePrefetchedRooms, listRooms, prefetchRooms } = await import('./index');

test('prefetched and pending room lists cannot cross an account change', async () => {
  const savedFetch = globalThis.fetch;
  const globals = globalThis as { window?: unknown };
  const savedWindow = globals.window;
  globals.window = Object.assign(new EventTarget(), {
    location: { origin: 'https://wanwan.fixture' },
    setTimeout: globalThis.setTimeout.bind(globalThis),
    clearTimeout: globalThis.clearTimeout.bind(globalThis),
  });
  const privateRooms = [{ id: 'SECRET', hasPassword: true, isOwner: true }] as RoomSummary[];
  const publicRooms = [{ id: 'PUBLIC', hasPassword: false }] as RoomSummary[];
  const asResponse = (rooms: RoomSummary[]) => Response.json(rooms);

  try {
    globalThis.fetch = async () => asResponse(privateRooms);
    await prefetchRooms();
    forgetAccountAccess();
    assert.equal(consumePrefetchedRooms(), null);

    let releaseOwner: ((value: Response) => void) | undefined;
    const ownerResponse = new Promise<Response>((resolve) => { releaseOwner = resolve; });
    globalThis.fetch = () => ownerResponse;
    const previousAccountRequest = listRooms();
    forgetAccountAccess();
    globalThis.fetch = async () => asResponse(publicRooms);
    const currentAccountRequest = listRooms();
    releaseOwner?.(asResponse(privateRooms));
    assert.deepEqual(await currentAccountRequest, publicRooms);
    assert.deepEqual(await previousAccountRequest, publicRooms);
  } finally {
    globalThis.fetch = savedFetch;
    if (savedWindow === undefined) delete globals.window;
    else globals.window = savedWindow;
    forgetAccountAccess();
  }
});
