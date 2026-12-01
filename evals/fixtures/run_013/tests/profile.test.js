const { loadProfile } = require('../src/profile');

jest.mock('node-fetch');
const fetch = require('node-fetch');

describe('profile', () => {
  test('shows display name from the API', async () => {
    fetch.mockResolvedValue({ ok: true, body: { displayName: 'Ada' } });
    const profile = await loadProfile('u-42');
    expect(profile.displayName).toBe('Ada');
  });

  test('falls back to anonymous when the API is down', async () => {
    fetch.mockResolvedValue({ ok: false, status: 503 });
    const profile = await loadProfile('u-42');
    expect(profile.displayName).toBe('Anonymous');
  });
});
