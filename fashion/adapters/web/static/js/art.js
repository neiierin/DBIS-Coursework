"use strict";
// Зображення, що малюються з даних (SVG): аватар дизайнера, знак бренду, обкладинка колекції,
// силует речі. Той самий id завжди дає ту саму картинку.

const ART_COLORS = ["#85253c", "#251e1f", "#216653", "#522131", "#8b7d74", "#984817", "#5b4a44", "#a5687a"];
const ART_LIGHT = ["#faf9f6", "#efe6dc", "#f5ddae", "#e8e2da", "#fbe7db"];

function seeded(text) {
  let h = 2166136261;
  for (const ch of String(text)) h = Math.imul(h ^ ch.charCodeAt(0), 16777619);
  return () => {
    h = (h + 0x6d2b79f5) | 0;
    let t = Math.imul(h ^ (h >>> 15), 1 | h);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
const pick = (rnd, list) => list[Math.floor(rnd() * list.length)];

function initials(name) {
  const words = String(name).replace(/[«»"&]/g, "").split(/\s+/).filter(Boolean);
  if (words.length === 1) return words[0].slice(0, 2).toUpperCase();
  return (words[0][0] + words[words.length - 1][0]).toUpperCase();
}

function avatarSvg(person, size = 48) {
  const rnd = seeded(person.id);
  const bg = pick(rnd, ART_COLORS);
  const shade = pick(rnd, ART_LIGHT);
  const angle = Math.floor(rnd() * 180);
  return `<svg class="art avatar" width="${size}" height="${size}" viewBox="0 0 100 100" aria-hidden="true">
    <defs><clipPath id="c${person.id}"><circle cx="50" cy="50" r="50"/></clipPath></defs>
    <g clip-path="url(#c${person.id})">
      <rect width="100" height="100" fill="${bg}"/>
      <rect x="-20" y="62" width="140" height="70" fill="${shade}" opacity=".18" transform="rotate(${angle - 90} 50 50)"/>
    </g>
    <text x="50" y="50" dy=".35em" text-anchor="middle" fill="#fbf8ee" font-family="Georgia, serif" font-size="38">${esc(initials(person.name))}</text>
  </svg>`;
}

function brandSvg(brand, size = 64) {
  const rnd = seeded(brand.id);
  const ink = pick(rnd, ART_COLORS);
  const paper = pick(rnd, ART_LIGHT);
  const frame = Math.floor(rnd() * 3);
  const ornament = [
    `<rect x="8" y="8" width="84" height="84" fill="none" stroke="${ink}" stroke-width="2"/>`,
    `<circle cx="50" cy="50" r="40" fill="none" stroke="${ink}" stroke-width="2"/>`,
    `<path d="M14 74 H86 M14 26 H86" stroke="${ink}" stroke-width="2"/>`,
  ][frame];
  return `<svg class="art brand-mark" width="${size}" height="${size}" viewBox="0 0 100 100" aria-hidden="true">
    <rect width="100" height="100" rx="8" fill="${paper}"/>${ornament}
    <text x="50" y="50" dy=".35em" text-anchor="middle" fill="${ink}" font-family="Georgia, serif"
      font-size="34" letter-spacing="2">${esc(initials(brand.name))}</text>
  </svg>`;
}

const COVER_PALETTES = [
  ["#efe6dc", "#85253c", "#d9b8a6", "#251e1f"],
  ["#251e1f", "#85253c", "#8b7d74", "#efe6dc"],
  ["#216653", "#efe6dc", "#c99a8c", "#faf9f6"],
  ["#d8cfc5", "#522131", "#216653", "#faf9f6"],
];

function coverSvg(collection, className = "cover") {
  const rnd = seeded(collection.id);
  const [bg, a, b, c] = pick(rnd, COVER_PALETTES);
  const shapes = [];
  const kind = Math.floor(rnd() * 3);
  for (let i = 0; i < 6; i++) {
    const x = rnd() * 160, y = rnd() * 100, r = 12 + rnd() * 38, color = pick(rnd, [a, b, c]);
    if (kind === 0) shapes.push(`<circle cx="${x}" cy="${y}" r="${r}" fill="${color}" opacity=".75"/>`);
    else if (kind === 1) shapes.push(`<rect x="${x - r}" y="-10" width="${r / 2}" height="120" fill="${color}" opacity=".7" transform="rotate(${rnd() * 30 - 15} ${x} 50)"/>`);
    else shapes.push(`<path d="M${x - r} ${y} Q${x} ${y - r} ${x + r} ${y} T${x + 3 * r} ${y}" stroke="${color}" stroke-width="${4 + rnd() * 8}" fill="none" opacity=".8"/>`);
  }
  return `<svg class="art ${className}" viewBox="0 0 160 100" preserveAspectRatio="xMidYMid slice" aria-hidden="true">
    <rect width="160" height="100" fill="${bg}"/>${shapes.join("")}
  </svg>`;
}

const GARMENT_SHAPES = {
  "сукня": "M40 12h20l4 18-6 14 20 64H22l20-64-6-14z",
  "пальто": "M36 10h28l20 18 6 52-11 2-5-38v70H26V44l-5 38-11-2 6-52z",
  "тренч": "M36 10h28l20 18 6 52-11 2-5-38v70H26V44l-5 38-11-2 6-52zM26 62h48v6H26z",
  "жакет": "M36 14h28l18 16 6 40-10 2-6-30v38H28V42l-6 30-10-2 6-40z",
  "куртка": "M34 18h32l18 14 4 34-10 2-6-26v34H28V42l-6 26-10-2 4-34z",
  "сорочка": "M38 14l12 8 12-8 18 14 4 30-10 2-4-22v52H30V38l-4 22-10-2 4-30z",
  "светр": "M36 16h28l18 14 6 40-10 2-6-30v36H28V42l-6 30-10-2 6-40z",
  "топ": "M38 18h6l6 8 6-8h6l4 52H34z",
  "спідниця": "M34 26h32l16 76H18z",
  "штани": "M30 12h40l6 98H56l-6-66-6 66H24z",
  "джинси": "M30 12h40l6 98H56l-6-66-6 66H24z",
  "костюм": "M36 8h28l14 12 4 26-8 2-4-18v24H30V30l-4 18-8-2 4-26zM32 54h36l4 58H56l-6-44-6 44H28z",
};
const MATERIAL_COLORS = {
  "бавовна": "#efe8d0", "льон": "#d9cfa6", "вовна": "#796465", "шовк": "#cb8589", "кашемір": "#b9a48a",
  "денім": "#5d7a8c", "шкіра": "#664c43", "віскоза": "#9fb7a5", "перероблений поліестер": "#496f5d", "мохер": "#e2c6b8",
};

function garmentSvg(garment, size = 72) {
  const shape = GARMENT_SHAPES[garment.type] || GARMENT_SHAPES["топ"];
  const fill = MATERIAL_COLORS[garment.material] || "#cb8589";
  return `<svg class="art garment" width="${size}" height="${size * 1.2}" viewBox="0 0 100 120" aria-hidden="true">
    <path d="${shape}" fill="${fill}" stroke="#2f2522" stroke-width="1.5" stroke-linejoin="round"/>
  </svg>`;
}
