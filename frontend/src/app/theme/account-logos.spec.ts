/// <reference types="node" />
import { createHash } from 'node:crypto';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { ACCOUNT_LOGOS, LOGO_SLUG, accountLogo } from './account-logos';

const DIR = join(__dirname, '../../assets/logos');
/** Single source for the SVG rules, shared with tools/account-logos/normalize.py. */
const RULES: {
  allowed_elements: string[];
  allowed_attributes: string[];
  allowed_style_properties: string[];
  forbidden_elements: string[];
  forbidden_text: string[];
  forbidden_regex: string[];
  forbidden_attr_chars: string[];
  max_bytes: number;
} = JSON.parse(
  readFileSync(join(__dirname, '../../../../tools/account-logos/svg-rules.json'), 'utf8'),
);

const svgs = () => ACCOUNT_LOGOS.filter((l) => l.file.endsWith('.svg'));
const parse = (text: string) => new DOMParser().parseFromString(text, 'image/svg+xml');
const numbers = (viewBox: string | null) =>
  (viewBox ?? '')
    .trim()
    .split(/[\s,]+/)
    .map(Number);

const PNG_SIGNATURE = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
const PNG_CHUNKS = new Set(['IHDR', 'PLTE', 'tRNS', 'IDAT', 'IEND']);

/** [width, height]: SVG → the OUTERMOST element's viewBox (never a regex over the text); PNG → IHDR, after checking
 *  the signature and walking every chunk (length, type, data, CRC): only the normaliser's IHDR/PLTE/tRNS/IDAT/IEND
 *  kinds, IHDR first, IEND last. */
function dimensions(path: string): [number, number] {
  if (path.endsWith('.png')) {
    const b = readFileSync(path);
    expect(b.subarray(0, 8).equals(PNG_SIGNATURE), `${path}: PNG signature`).toBe(true);
    expect(b.toString('latin1', 12, 16), `${path}: IHDR at offset 12`).toBe('IHDR');
    const types: string[] = [];
    for (let pos = 8; pos < b.length;) {
      expect(pos + 12, `${path}: truncated chunk at ${pos}`).toBeLessThanOrEqual(b.length);
      const size = b.readUInt32BE(pos);
      types.push(b.toString('latin1', pos + 4, pos + 8));
      pos += 12 + size;
      expect(pos, `${path}: chunk ${types.at(-1)} overruns the file`).toBeLessThanOrEqual(b.length);
    }
    expect(
      types.filter((t) => !PNG_CHUNKS.has(t)),
      `${path}: chunk types`,
    ).toEqual([]);
    expect(types.at(-1), `${path}: last chunk`).toBe('IEND');
    expect(types.indexOf('IEND'), `${path}: IEND only at the end`).toBe(types.length - 1);
    return [b.readUInt32BE(16), b.readUInt32BE(20)];
  }
  const [, , w, h] = numbers(
    parse(readFileSync(path, 'utf8')).documentElement.getAttribute('viewBox'),
  );
  return [w, h];
}

const SVG_NS = 'http://www.w3.org/2000/svg';
const XML_NS = 'http://www.w3.org/XML/1998/namespace';
const XLINK_NS = 'http://www.w3.org/1999/xlink';
const XMLNS_NS = 'http://www.w3.org/2000/xmlns/';

/** An attribute's name as svg-rules.json spells it (`fill`, `xlink:href`, `xml:space`); null for any other
 *  namespace (an editor's `inkscape:label`, which the normaliser drops). */
/** CSS whitespace only, as tools/account-logos/normalize.py trims it: `String.prototype.trim` would also remove
 *  U+FEFF and no-break spaces, which CSS reads as part of the property name. */
const cssTrim = (s: string) => s.replace(/^[ \t\n\r\f]+|[ \t\n\r\f]+$/g, '');

function ruleName(a: Attr): string | null {
  if (a.namespaceURI === null) return a.localName;
  if (a.namespaceURI === XLINK_NS) return `xlink:${a.localName}`;
  if (a.namespaceURI === XML_NS) return `xml:${a.localName}`;
  return null;
}

/** Every rule offence in one SVG's text: the raw-text pass, then a DOM walk that re-checks each attribute value and
 *  each element's own text after the parser has decoded character references (`&#117;rl(…)` is `url(…)` in the DOM).
 *  Also rejected: any element outside the SVG namespace (an XHTML `<iframe>` / `<img>` would load in a standalone SVG
 *  document), any processing instruction or doctype at document level, and a backslash anywhere (a CSS escape such
 *  as `\75 rl(` spells `url(` past the regex). On top of those blocklists the file must stay inside the allowlists
 *  (#187): every SVG element in `allowed_elements`, every attribute in `allowed_attributes` (namespace declarations
 *  aside), every `style` declaration's property in `allowed_style_properties` — a name the lists do not know is an
 *  offence even when no blocklist rule names it. */
export function svgOffences(file: string, text: string): string[] {
  const forbidden = new Set(RULES.forbidden_elements);
  const allowedElements = new Set(RULES.allowed_elements);
  const allowedAttributes = new Set(RULES.allowed_attributes);
  const allowedStyle = new Set(RULES.allowed_style_properties);
  const regexes = RULES.forbidden_regex.map((r) => new RegExp(r, 'i'));
  const banned = (where: string, value: string) => [
    ...RULES.forbidden_text
      .filter((t) => value.toLowerCase().includes(t.toLowerCase()))
      .map((t) => `${file}: ${where}: forbidden text "${t}"`),
    ...regexes.filter((r) => r.test(value)).map((r) => `${file}: ${where}: forbidden pattern ${r}`),
    ...RULES.forbidden_attr_chars
      .filter((c) => value.includes(c))
      .map((c) => `${file}: ${where}: forbidden character "${c}"`),
  ];
  const out = banned('raw text', text);
  const doc = parse(text);
  if (doc.getElementsByTagName('parsererror').length > 0) return [...out, `${file}: parse error`];
  for (const n of Array.from(doc.childNodes)) {
    if (n.nodeType === 7) out.push(`${file}: <?${n.nodeName}?>: processing instruction`);
    if (n.nodeType === 10) out.push(`${file}: <!DOCTYPE ${n.nodeName}>: doctype`);
  }
  for (const el of Array.from(doc.getElementsByTagName('*'))) {
    const foreign = el.namespaceURI !== SVG_NS;
    if (foreign) out.push(`${file}: <${el.localName}>: foreign-namespace element`);
    if (forbidden.has(el.localName)) out.push(`${file}: <${el.localName}>: forbidden element`);
    else if (!foreign && !allowedElements.has(el.localName))
      out.push(`${file}: <${el.localName}>: element not in the allowlist`);
    for (const a of Array.from(el.attributes)) {
      const where = `<${el.localName} ${a.name}="${a.value}">`;
      const handler = a.localName.toLowerCase().startsWith('on');
      const base = a.namespaceURI === XML_NS && a.localName === 'base';
      const declaration =
        a.namespaceURI === XMLNS_NS || a.name === 'xmlns' || a.name.startsWith('xmlns:');
      const name = ruleName(a);
      if (handler) out.push(`${file}: ${where}: event handler`);
      if (a.localName === 'href' && !a.value.startsWith('#'))
        out.push(`${file}: ${where}: non-fragment href`);
      if (base) out.push(`${file}: ${where}: xml:base retargets fragment references`);
      // the more specific message above stands alone; anything else unknown to the list is named here
      if (!handler && !base && !declaration && (name === null || !allowedAttributes.has(name)))
        out.push(`${file}: ${where}: attribute not in the allowlist`);
      if (name === 'style')
        for (const declared of a.value.split(';')) {
          if (!cssTrim(declared)) continue;
          const colon = declared.indexOf(':');
          const property = cssTrim(colon < 0 ? declared : declared.slice(0, colon));
          if (
            colon < 0 ||
            !/^[A-Za-z-]+$/.test(property) ||
            !allowedStyle.has(property.toLowerCase())
          )
            out.push(`${file}: ${where}: style property "${property}" not in the allowlist`);
        }
      out.push(...banned(where, a.value));
    }
    const ownText = Array.from(el.childNodes)
      .filter((n) => n.nodeType === 3 || n.nodeType === 4)
      .map((n) => n.nodeValue ?? '')
      .join('');
    out.push(...banned(`<${el.localName}> text`, ownText));
  }
  return out;
}

describe('bundled institution logos (#175)', () => {
  it('every manifest entry has a square file and every file is in the manifest', () => {
    const files = readdirSync(DIR);
    expect(new Set(ACCOUNT_LOGOS.map((l) => l.file))).toEqual(new Set(files));
    for (const l of ACCOUNT_LOGOS) {
      expect(l.slug).toMatch(LOGO_SLUG);
      const hashed = new RegExp(`^${l.slug}\\.([0-9a-f]{8})\\.(svg|png)$`).exec(l.file);
      expect(hashed, l.file).not.toBeNull();
      const digest = createHash('sha256')
        .update(readFileSync(join(DIR, l.file)))
        .digest('hex');
      expect(hashed![1], `${l.file} content hash`).toBe(digest.slice(0, 8));
      const [w, h] = dimensions(join(DIR, l.file));
      expect(w, l.file).toBeGreaterThan(0);
      expect(w, l.file).toBe(h);
      expect(statSync(join(DIR, l.file)).size, l.file).toBeLessThanOrEqual(RULES.max_bytes);
      if (l.file.endsWith('.png')) expect(w, l.file).toBeGreaterThanOrEqual(180);
    }
  });

  it("every svg is the normaliser's wrap: one child <svg> centred by the 1.16 formula", () => {
    for (const l of svgs()) {
      const root = parse(readFileSync(join(DIR, l.file), 'utf8')).documentElement;
      expect(root.localName, l.file).toBe('svg');
      const [, , s] = numbers(root.getAttribute('viewBox'));
      expect(root.children.length, l.file).toBe(1);
      const inner = root.children[0];
      expect(inner.localName, l.file).toBe('svg');
      expect(inner.getAttribute('viewBox'), l.file).toBeTruthy();
      const [x, y, w, h] = ['x', 'y', 'width', 'height'].map((a) => Number(inner.getAttribute(a)));
      expect(s, l.file).toBeCloseTo(Math.max(w, h) * 1.16, 2);
      expect(x, l.file).toBeCloseTo((s - w) / 2, 2);
      expect(y, l.file).toBeCloseTo((s - h) / 2, 2);
    }
  });

  it('svg files obey tools/account-logos/svg-rules.json', () => {
    for (const l of svgs()) {
      expect(svgOffences(l.file, readFileSync(join(DIR, l.file), 'utf8'))).toEqual([]);
    }
  });

  it('reports forbidden content hidden behind character references in attributes and text', () => {
    const svg = (body: string) =>
      `<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 4 4">${body}</svg>`;
    expect(svgOffences('ok.svg', svg(`<rect fill="url(#g)" stroke="url('#g')"/>`))).toEqual([]);
    expect(svgOffences('a.svg', svg(`<rect fill="&#117;rl(https://evil/x.svg#g)"/>`))).toEqual([
      expect.stringMatching(
        /^a\.svg: <rect fill="url\(https:\/\/evil\/x\.svg#g\)">: forbidden pattern/,
      ),
    ]);
    expect(
      svgOffences('b.svg', svg(`<rect style="fill:url(&#100;ata:image/png;base64,AA)"/>`)),
    ).toEqual(
      expect.arrayContaining([
        expect.stringMatching(/^b\.svg: <rect style=.*: forbidden text "data:"/),
      ]),
    );
    expect(svgOffences('c.svg', svg(`<title>&#117;rl(//evil/x)</title>`))).toEqual([
      expect.stringMatching(/^c\.svg: <title> text: forbidden pattern/),
    ]);
    expect(svgOffences('d.svg', svg(`<use xlink:href="http://evil/x.svg#a"/>`))).toEqual([
      expect.stringMatching(/^d\.svg: <use xlink:href=.*non-fragment href/),
    ]);
    expect(svgOffences('e.svg', svg(`<rect onclick="x()"/><script/>`))).toHaveLength(2);
    expect(svgOffences('f.svg', '<svg')).toEqual([expect.stringMatching(/^f\.svg: parse error/)]);
  });

  it('reports PIs, CSS escapes, string-URL CSS functions and foreign-namespace elements', () => {
    const NS = 'xmlns="http://www.w3.org/2000/svg" viewBox="0 0 4 4"';
    const XHTML = 'xmlns="http://www.w3.org/1999/xhtml"';
    const payloads: [string, string, RegExp][] = [
      [
        'pi.svg',
        `<?xml-stylesheet type="text/css" href="https://evil.example/x.css"?><svg ${NS}/>`,
        /: <\?xml-stylesheet\?>: processing instruction$/,
      ],
      [
        'esc.svg',
        `<svg ${NS}><rect style="fill:\\75 rl(https://evil.example/x.svg#g)"/></svg>`,
        /forbidden character "\\"/,
      ],
      [
        'set.svg',
        `<svg ${NS} style="background-image:image-set('https://evil.example/p.png' 1x)"/>`,
        /forbidden pattern \/image-set/,
      ],
      [
        'srcdoc.svg',
        `<svg ${NS}><iframe ${XHTML} srcdoc="&lt;script&gt;1&lt;/script&gt;"/></svg>`,
        /<iframe>: foreign-namespace element/,
      ],
      [
        'js.svg',
        `<svg ${NS}><iframe ${XHTML} src="javascript:1"/></svg>`,
        /<iframe>: foreign-namespace element/,
      ],
      [
        'img.svg',
        `<svg ${NS}><img ${XHTML} src="https://evil.example/t.gif"/></svg>`,
        /<img>: foreign-namespace element/,
      ],
      [
        'image.svg',
        `<svg ${NS} style="background:image('https://evil.example/p.png')"/>`,
        /forbidden pattern \/image\\\(/,
      ],
      [
        'fade.svg',
        `<svg ${NS}><rect style="fill:cross-fade(url(#a), url(#b), 50%)"/></svg>`,
        /forbidden pattern \/cross-fade/,
      ],
      [
        'base.svg',
        `<svg ${NS} xml:base="https://evil.example/"><use href="#a"/></svg>`,
        /xml:base retargets fragment references/,
      ],
    ];
    for (const [file, text, offence] of payloads) {
      const found = svgOffences(file, text);
      expect(found.length, file).toBeGreaterThan(0);
      expect(found, file).toEqual(expect.arrayContaining([expect.stringMatching(offence)]));
    }
    expect(svgOffences('ok.svg', `<svg ${NS}><rect fill="url(#g)"/></svg>`)).toEqual([]);
  });

  it('reports elements, attributes and style properties outside the allowlists (#187)', () => {
    const NS = 'xmlns="http://www.w3.org/2000/svg" viewBox="0 0 4 4"';
    const payloads: [string, string, RegExp][] = [
      ['text.svg', `<svg ${NS}><text>x</text></svg>`, /<text>: element not in the allowlist$/],
      [
        'pattern.svg',
        `<svg ${NS}><pattern id="p"/></svg>`,
        /<pattern>: element not in the allowlist$/,
      ],
      [
        'marker.svg',
        `<svg ${NS}><marker id="m"/></svg>`,
        /<marker>: element not in the allowlist$/,
      ],
      ['a.svg', `<svg ${NS}><a href="#x"/></svg>`, /<a>: element not in the allowlist$/],
      [
        'feimage.svg',
        `<svg ${NS}><filter id="f"><feImage/></filter></svg>`,
        /<feImage>: element not in the allowlist$/,
      ],
      ['switch.svg', `<svg ${NS}><switch/></svg>`, /<switch>: element not in the allowlist$/],
      [
        'data.svg',
        `<svg ${NS}><rect data-name="x"/></svg>`,
        /<rect data-name="x">: attribute not in the allowlist$/,
      ],
      [
        'font.svg',
        `<svg ${NS}><rect font-family="Arial"/></svg>`,
        /<rect font-family="Arial">: attribute not in the allowlist$/,
      ],
      [
        'tab.svg',
        `<svg ${NS}><rect tabindex="0"/></svg>`,
        /<rect tabindex="0">: attribute not in the allowlist$/,
      ],
      [
        'role.svg',
        `<svg ${NS}><rect role="img"/></svg>`,
        /<rect role="img">: attribute not in the allowlist$/,
      ],
      [
        'bg.svg',
        `<svg ${NS} enable-background="new"/>`,
        /<svg enable-background="new">: attribute not in the allowlist$/,
      ],
      [
        'req.svg',
        `<svg ${NS}><g requiredExtensions="x"/></svg>`,
        /<g requiredExtensions="x">: attribute not in the allowlist$/,
      ],
      [
        's-font.svg',
        `<svg ${NS}><rect style="font-family:Arial"/></svg>`,
        /style property "font-family" not in the allowlist$/,
      ],
      [
        's-var.svg',
        `<svg ${NS}><rect style="--x:1"/></svg>`,
        /style property "--x" not in the allowlist$/,
      ],
      [
        's-beh.svg',
        `<svg ${NS}><rect style="fill:#fff;behavior:none"/></svg>`,
        /style property "behavior" not in the allowlist$/,
      ],
      [
        's-nocolon.svg',
        `<svg ${NS}><rect style="fill"/></svg>`,
        /style property "fill" not in the allowlist$/,
      ],
      [
        's-bgimg.svg',
        `<svg ${NS}><rect style="background-image:none"/></svg>`,
        /style property "background-image" not in the allowlist$/,
      ],
    ];
    for (const [file, text, offence] of payloads) {
      const found = svgOffences(file, text);
      expect(found.length, file).toBeGreaterThan(0);
      expect(found, file).toEqual(expect.arrayContaining([expect.stringMatching(offence)]));
    }
    expect(svgOffences('script.svg', `<svg ${NS}><script/></svg>`)).toEqual([
      expect.stringMatching(/^script\.svg: <script>: forbidden element$/),
    ]);
    expect(svgOffences('on.svg', `<svg ${NS}><rect onclick="x()"/></svg>`)).toEqual([
      expect.stringMatching(/^on\.svg: <rect onclick="x\(\)">: event handler$/),
    ]);
    expect(
      svgOffences(
        'inkscape.svg',
        `<svg ${NS} xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"><g inkscape:label="x"/></svg>`,
      ),
    ).toEqual([
      expect.stringMatching(
        /^inkscape\.svg: <g inkscape:label="x">: attribute not in the allowlist$/,
      ),
    ]);
    const clean = [
      `<svg ${NS}><g id="g1" class="c" transform="translate(1 2)"/></svg>`,
      `<svg ${NS}><path d="M0 0" fill="#000" fill-rule="evenodd" style="fill:#fff; stroke-width:2;"/></svg>`,
      `<svg ${NS} xmlns:xlink="http://www.w3.org/1999/xlink"><use xlink:href="#a"/></svg>`,
      `<svg ${NS} xml:space="preserve"><rect/></svg>`,
      `<svg ${NS}><defs><linearGradient id="g" gradientUnits="userSpaceOnUse" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#fff"/></linearGradient></defs></svg>`,
      `<svg ${NS}><defs><filter id="f"><feColorMatrix type="matrix" values="1 0 0 0 0 0 1 0 0 0 0 0 1 0 0 0 0 0 1 0"/></filter></defs></svg>`,
    ];
    for (const text of clean) expect(svgOffences('clean.svg', text), text).toEqual([]);
    // review of #187: only CSS whitespace is trimmed, and a property is ASCII letters and hyphens — the normaliser
    // reads these the same way (tools/account-logos/test_normalize.py)
    for (const before of ['\ufeff', '\u00a0', '\u2003'])
      expect(
        svgOffences('space.svg', `<svg ${NS}><rect style="${before}fill:#fff"/></svg>`),
        JSON.stringify(before),
      ).toEqual([expect.stringMatching(/style property ".fill" not in the allowlist$/)]);
    expect(svgOffences('kelvin.svg', `<svg ${NS}><rect style="stro\u212ae:#fff"/></svg>`)).toEqual([
      expect.stringMatching(/style property "stro\u212ae" not in the allowlist$/),
    ]);
    expect(
      svgOffences('case.svg', `<svg ${NS}><rect style=" FILL : #fff ;\tStroke:none"/></svg>`),
    ).toEqual([]);
    const allowed = new Set(RULES.allowed_elements);
    for (const el of RULES.forbidden_elements) expect(allowed.has(el), el).toBe(false);
    for (const el of [
      'text',
      'image',
      'feImage',
      'a',
      'style',
      'script',
      'foreignObject',
      'pattern',
      'marker',
    ]) {
      expect(allowed.has(el), el).toBe(false);
    }
  });

  it('slugs are unique and labels non-empty', () => {
    expect(ACCOUNT_LOGOS.length).toBeGreaterThan(0);
    expect(new Set(ACCOUNT_LOGOS.map((l) => l.slug)).size).toBe(ACCOUNT_LOGOS.length);
    for (const l of ACCOUNT_LOGOS) expect(l.label.trim(), l.slug).not.toBe('');
  });

  it('accountLogo resolves a slug and returns undefined for unknown / null', () => {
    expect(accountLogo('cathay-united')?.label).toBe('國泰世華');
    expect(accountLogo('nope')).toBeUndefined();
    expect(accountLogo(null)).toBeUndefined();
    expect(accountLogo(undefined)).toBeUndefined();
  });
});
