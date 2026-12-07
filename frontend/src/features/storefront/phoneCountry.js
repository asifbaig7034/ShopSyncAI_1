import { COUNTRY_CALLING_CODES } from './countryCallingCodes.js';

const regionNames = typeof Intl.DisplayNames === 'function'
  ? new Intl.DisplayNames(['en'], { type: 'region' }) : null;
const specialNames = { AC: 'Ascension Island', TA: 'Tristan da Cunha', XK: 'Kosovo' };

export const COUNTRY_OPTIONS = COUNTRY_CALLING_CODES.map(([country, callingCode]) => ({
  country,
  callingCode,
  name: specialNames[country] || regionNames?.of(country) || country,
})).sort((left, right) => left.name.localeCompare(right.name));

const callingCodeByCountry = new Map(COUNTRY_CALLING_CODES);

export function searchCountryCodes(query) {
  const terms = String(query || '').trim().toLowerCase().split(/\s+/).filter(Boolean);
  if (!terms.length) return COUNTRY_OPTIONS;
  return COUNTRY_OPTIONS.filter(({ country, callingCode, name }) => terms.every((term) => {
    const digits = term.replace(/[^0-9]/g, '');
    return name.toLowerCase().includes(term) || country.toLowerCase().includes(term)
      || (digits && callingCode.startsWith(digits));
  }));
}

/** Keep the selected country separate from the phone; neither value proves identity. */
export function internationalContactPhone(country, value) {
  const callingCode = callingCodeByCountry.get(country);
  if (!callingCode) throw new Error('Choose a country calling code.');
  const raw = String(value || '').trim();
  if (!/^\+?[0-9 ()-]+$/.test(raw)) throw new Error('Enter a phone number using digits, spaces, or dashes.');
  let number = raw.replace(/\D/g, '');
  if (raw.startsWith('00')) number = number.slice(2);
  if (raw.startsWith('+') || raw.startsWith('00')) {
    if (!number.startsWith(callingCode)) throw new Error('This number does not match the selected country code.');
    // People commonly paste +92 0300... or +44 07... with the domestic
    // trunk zero. WhatsApp expects the corresponding international number.
    if ((country === 'PK' && /^9203\d{9}$/.test(number))
        || (country === 'GB' && /^4407\d{9}$/.test(number))) {
      number = callingCode + number.slice(callingCode.length + 1);
    }
  } else {
    // Pakistan and UK mobile numbers often include a domestic leading zero;
    // international mobile numbers omit it. Do not strip zero for all countries:
    // it is part of the actual number in some (for example, Italy).
    if ((country === 'PK' && /^03\d{9}$/.test(number))
        || (country === 'GB' && /^07\d{9}$/.test(number))) number = number.slice(1);
    // A customer may type the whole international number without '+' after
    // selecting a country. Avoid adding +92 or +44 twice in that case.
    if (!((country === 'PK' && /^923\d{9}$/.test(number))
          || (country === 'GB' && /^447\d{9}$/.test(number)))) number = callingCode + number;
  }
  if (!/^[1-9]\d{7,14}$/.test(number)) {
    throw new Error('Enter a complete international number (8 to 15 digits, including country code).');
  }
  return `+${number}`;
}
