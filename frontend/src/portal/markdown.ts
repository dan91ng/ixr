// The small part of Markdown the tutorials use. The result is data for the template, never HTML, so nothing can be injected.
export interface Tutorial { id: number; title: string; platform: string; body: string; downloads: { label: string; url: string }[] }
export interface Piece { text: string; bold?: boolean; href?: string }
export interface Picture { alt: string; src: string }
export type Block =
  | { kind: "text" | "heading" | "note"; pieces: Piece[] }
  | { kind: "steps" | "list"; items: Piece[][] }
  | { kind: "pictures"; pictures: Picture[] };

export const safeUrl = (url: string) => (/^https?:\/\//i.test(url) ? url : undefined);

export function inline(text: string): Piece[] {
  const out: Piece[] = [];
  let end = 0;
  for (const m of text.matchAll(/\*\*(.+?)\*\*|\[([^\]]+)\]\(([^)\s]+)\)/g)) {
    if (m.index > end) out.push({ text: text.slice(end, m.index) });
    out.push(m[1] !== undefined ? { text: m[1], bold: true } : { text: m[2], href: safeUrl(m[3]) });
    end = m.index + m[0].length;
  }
  if (end < text.length) out.push({ text: text.slice(end) });
  return out;
}

export function parse(t: Tutorial, base = "/api/portal"): Block[] {
  const out: Block[] = [];
  const list = (kind: "steps" | "list", item: Piece[]) => {
    const last = out[out.length - 1];
    if (last?.kind === kind) last.items.push(item);
    else out.push({ kind, items: [item] });
  };
  for (const line of t.body.split("\n").map((x) => x.trim()).filter(Boolean)) {
    let m: RegExpMatchArray | null;
    if ((m = line.match(/^!\[(.*?)\]\(image:([\w.-]+)\)$/))) {
      const picture = { alt: m[1], src: `${base}/tutorials/${t.id}/images/${m[2]}` };
      const last = out[out.length - 1];
      if (last?.kind === "pictures") last.pictures.push(picture);
      else out.push({ kind: "pictures", pictures: [picture] });
    } else if ((m = line.match(/^\d+\.\s+(.+)$/))) list("steps", inline(m[1]));
    else if ((m = line.match(/^[-*]\s+(.+)$/))) list("list", inline(m[1]));
    else if ((m = line.match(/^#{1,6}\s+(.+)$/))) out.push({ kind: "heading", pieces: inline(m[1]) });
    else if ((m = line.match(/^>\s*(.+)$/))) out.push({ kind: "note", pieces: inline(m[1]) });
    else out.push({ kind: "text", pieces: inline(line) });
  }
  return out;
}
