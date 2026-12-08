import assert from 'node:assert/strict';
import { test } from 'node:test';
import { internationalContactPhone, searchCountryCodes } from './phoneCountry.js';

test('country search includes a shared calling code and specific country names', () => {
  const shared = searchCountryCodes('+1').map((option) => option.country);
  assert.ok(shared.includes('US'));
  assert.ok(shared.includes('CA'));
  assert.equal(searchCountryCodes('Pakistan')[0].callingCode, '92');
  assert.equal(searchCountryCodes('United Kingdom')[0].callingCode, '44');
});

test('mobile numbers use the selected country and do not change unrelated significant zeroes', () => {
  assert.equal(internationalContactPhone('PK', '0300 1234567'), '+923001234567');
  assert.equal(internationalContactPhone('PK', '300 1234567'), '+923001234567');
  assert.equal(internationalContactPhone('PK', '+92 300 1234567'), '+923001234567');
  assert.equal(internationalContactPhone('PK', '92300 1234567'), '+923001234567');
  assert.equal(internationalContactPhone('PK', '+92 0300 1234567'), '+923001234567');
  assert.equal(internationalContactPhone('PK', '0092 300 1234567'), '+923001234567');
  assert.equal(internationalContactPhone('GB', '07123 456789'), '+447123456789');
  assert.equal(internationalContactPhone('GB', '447123456789'), '+447123456789');
  assert.equal(internationalContactPhone('IT', '06 6982 1'), '+390669821');
  assert.equal(internationalContactPhone('US', '(202) 555-0123'), '+12025550123');
  assert.throws(() => internationalContactPhone('PK', '+442071234567'), /does not match/);
  assert.throws(() => internationalContactPhone('PK', ''), /Enter a phone number/);
  assert.throws(() => internationalContactPhone('PK', 'abc'), /digits/);
});
