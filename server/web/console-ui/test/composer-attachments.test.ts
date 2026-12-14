import { describe, expect, it } from "vitest";
import {
  addAttachments,
  attachmentCount,
  attachmentFileContent,
  attachmentsSize,
  duplicateMessage,
  intakeFromTransfer,
  isImageFile,
  MAX_FILES,
  MAX_TOTAL,
  parseUriList,
  policyRefusalMessage,
  refusedByPolicy,
  removeAttachment,
  shortName,
  splitNew,
  uriListRefusal,
  UNUSABLE_COPY_REFUSAL,
  type ComposerAttachment,
} from "../src/console/composer-attachment-model";

let nextId = 0;
const file = (name: string, valueLength = 10, kind: ComposerAttachment["kind"] = "text"): ComposerAttachment => ({
  id: `id-${++nextId}`,
  kind,
  value: "x".repeat(valueLength),
  name,
});
const files = (count: number, valueLength = 10) => Array.from({ length: count }, (_, index) => file(`file-${index}.py`, valueLength));

describe("the ten-file cap", () => {
  it("is ten, the operator's number", () => {
    expect(MAX_FILES).toBe(10);
  });
  it("accepts a batch that lands exactly on ten", () => {
    const row = addAttachments(files(7), files(3));
    expect(row).toHaveLength(10);
  });
  it("refuses the eleventh file and keeps the row unchanged", () => {
    const row = files(10);
    expect(addAttachments(row, [file("eleventh.ts")])).toBe(row);
  });
  it("refuses an oversized batch whole, never partially", () => {
    const row = files(8);
    expect(addAttachments(row, files(3))).toBe(row);
  });
});

describe("the total-size cap", () => {
  it("is still 650k characters", () => {
    expect(MAX_TOTAL).toBe(650_000);
  });
  it("counts every attachment's value, name line included", () => {
    expect(attachmentsSize([file("a.py", 100), file("b.png", 250, "image")])).toBe(350);
  });
  it("refuses a batch that crosses the cap and keeps the row unchanged", () => {
    const row = [file("big.py", MAX_TOTAL - 10)];
    expect(addAttachments(row, [file("more.py", 11)])).toBe(row);
  });
  it("accepts a batch that lands exactly on the cap", () => {
    const row = addAttachments([file("big.py", MAX_TOTAL - 10)], [file("more.py", 10)]);
    expect(row).toHaveLength(2);
  });
});

describe("the add/remove reducer", () => {
  it("appends in order", () => {
    const first = file("first.py");
    const second = file("second.tsx");
    expect(addAttachments([first], [second]).map(item => item.name)).toEqual(["first.py", "second.tsx"]);
  });
  it("removes exactly one card by id and leaves the rest in order", () => {
    const [a, b, c] = files(3);
    expect(removeAttachment([a!, b!, c!], b!.id).map(item => item.id)).toEqual([a!.id, c!.id]);
  });
  it("removing an unknown id changes nothing", () => {
    const row = files(2);
    expect(removeAttachment(row, "no-such-id").map(item => item.id)).toEqual(row.map(item => item.id));
  });
  it("add then remove returns to the starting row", () => {
    const row = files(2);
    const extra = file("extra.md");
    expect(removeAttachment(addAttachments(row, [extra]), extra.id).map(item => item.id)).toEqual(row.map(item => item.id));
  });
});

describe("the count", () => {
  it("reads n/10 while there are attachments", () => {
    expect(attachmentCount([])).toBe("0/10");
    expect(attachmentCount(files(3))).toBe("3/10");
    expect(attachmentCount(files(10))).toBe("10/10");
  });
  it("drops when a card is removed", () => {
    const row = files(3);
    expect(attachmentCount(removeAttachment(row, row[0]!.id))).toBe("2/10");
  });
});

describe("the card label", () => {
  it("keeps a short name whole", () => {
    expect(shortName("app.py")).toBe("app.py");
  });
  it("shortens a long name in the middle but keeps the extension", () => {
    const label = shortName("a-very-long-module-name-that-keeps-going-and-going.tsx");
    expect(label.length).toBeLessThanOrEqual(24);
    expect(label.endsWith(".tsx")).toBe(true);
    expect(label).toContain("…");
  });
  it("drops the directory part", () => {
    expect(shortName("/home/op/notes.md")).toBe("notes.md");
  });
});

describe("the image predicate", () => {
  it("calls raster images images", () => {
    expect(isImageFile(new File([""], "shot.png", { type: "image/png" }))).toBe(true);
    expect(isImageFile(new File([""], "shot.jpg", { type: "image/jpeg" }))).toBe(true);
  });
  it("does not call svg an image (it is text with a text mime)", () => {
    expect(isImageFile(new File([""], "logo.svg", { type: "image/svg+xml" }))).toBe(false);
    expect(isImageFile(new File([""], "notes.txt", { type: "text/plain" }))).toBe(false);
  });
});

describe("the accept policy", () => {
  const png = () => new File([""], "shot.png", { type: "image/png" });
  const py = () => new File([""], "exploit.py", { type: "text/x-python" });
  it("the chat set turns nothing away — images included", () => {
    expect(refusedByPolicy([png(), py()], "full")).toEqual([]);
  });
  it("an engagement's text-only rule refuses exactly the images, in order", () => {
    // Names, not File objects: two File objects built in the same
    // millisecond differ only by lastModified, so deep-equality on them is
    // a clock race, not a policy check.
    expect(refusedByPolicy([png(), py(), png()], "text-only").map(f => f.name)).toEqual(["shot.png", "shot.png"]);
    expect(refusedByPolicy([py()], "text-only")).toEqual([]);
  });
  it("the refusal names the engagement inbox rule", () => {
    expect(policyRefusalMessage(1)).toContain("text files only");
    expect(policyRefusalMessage(3)).toContain("3 images");
    expect(policyRefusalMessage(3)).toContain("text files only");
  });
});

describe("the file content behind an attachment", () => {
  it("strips the reader's name prefix from a text attachment", () => {
    const attachment: ComposerAttachment = { id: "a", kind: "text", name: "scope.md", value: "scope.md\nin-scope: example.com" };
    expect(attachmentFileContent(attachment)).toBe("in-scope: example.com");
  });
  it("passes a value through unchanged when it carries no prefix", () => {
    const attachment: ComposerAttachment = { id: "b", kind: "text", name: "notes.txt", value: "no leading name line" };
    expect(attachmentFileContent(attachment)).toBe("no leading name line");
  });
  it("never strips an image's data URL", () => {
    const attachment: ComposerAttachment = { id: "c", kind: "image", name: "shot.png", value: "data:image/jpeg;base64,AAAA" };
    expect(attachmentFileContent(attachment)).toBe("data:image/jpeg;base64,AAAA");
  });
});

describe("the one intake", () => {
  const png = () => new File(["bits"], "shot.png", { type: "image/png" });
  it("files win over everything else on the payload", () => {
    const plan = intakeFromTransfer({
      files: [png()],
      types: ["text/uri-list", "text/plain"],
      getData: () => "file:///Users/op/scope.md",
    });
    expect(plan).toEqual({ action: "add", files: [expect.any(File)] });
  });
  it("harvests items with kind file when the files list is empty", () => {
    const plan = intakeFromTransfer({
      files: [],
      items: [{ kind: "string", type: "text/plain" }, { kind: "file", type: "image/png", getAsFile: () => png() }],
      types: ["Files"],
    });
    expect(plan.action).toBe("add");
    expect(plan.action === "add" && plan.files[0]?.name).toBe("shot.png");
  });
  it("a file:// uri-list refuses, naming the file and the browser limitation", () => {
    const plan = intakeFromTransfer({
      files: [],
      types: ["text/uri-list", "text/plain"],
      getData: (type) => (type === "text/uri-list" ? "file:///Users/op/notes/scope.md\nhttps://example.com/also" : "scope.md"),
    });
    expect(plan.action).toBe("refuse");
    expect(plan.action === "refuse" && plan.reason).toContain("scope.md");
    expect(plan.action === "refuse" && plan.reason).toContain("drag the file in");
  });
  it("an http(s)-only uri-list stays text — a pasted link is never swallowed", () => {
    const plan = intakeFromTransfer({
      files: [],
      types: ["text/uri-list", "text/plain"],
      getData: () => "https://example.com/report",
    });
    expect(plan).toEqual({ action: "text" });
  });
  it("plain text stays text", () => {
    const plan = intakeFromTransfer({ files: [], types: ["text/plain"], getData: () => "hello world" });
    expect(plan).toEqual({ action: "text" });
  });
  it("an unusable payload refuses with the browser's limitation", () => {
    const plan = intakeFromTransfer({ files: [], types: ["application/x-moz-file"] });
    expect(plan).toEqual({ action: "refuse", reason: UNUSABLE_COPY_REFUSAL });
  });
  it("an empty clipboard stays silent text", () => {
    expect(intakeFromTransfer({ files: [], types: [] })).toEqual({ action: "text" });
  });
});

describe("uri-list parsing", () => {
  it("splits lines, drops comments and blanks, keeps order", () => {
    expect(parseUriList("# comment\nfile:///a/b.txt\n\nhttps://example.com/x\r\n#trailer")).toEqual([
      "file:///a/b.txt",
      "https://example.com/x",
    ]);
  });
  it("the refusal names each file by its basename", () => {
    expect(uriListRefusal(["scope.md", "notes.txt"])).toContain("scope.md, notes.txt");
    expect(uriListRefusal(["scope.md", "a.md", "b.md", "c.md", "d.md"])).toContain("scope.md, a.md, b.md and 2 more");
  });
});

describe("duplicates", () => {
  const card = (id: string, name: string, value: string, kind: ComposerAttachment["kind"] = "text"): ComposerAttachment => ({ id, kind, name, value });
  it("the second paste of the same file is a duplicate", () => {
    const row = [card("a", "scope.md", "scope.md\nhello")];
    const { fresh, duplicates } = splitNew(row, [card("b", "scope.md", "scope.md\nhello")]);
    expect(fresh).toEqual([]);
    expect(duplicates.map((item) => item.name)).toEqual(["scope.md"]);
  });
  it("the same name with different content is NOT a duplicate", () => {
    const { fresh, duplicates } = splitNew([], [
      card("a", "image.png", "data:image/jpeg;base64,AAAA", "image"),
      card("b", "image.png", "data:image/jpeg;base64,BBBB", "image"),
    ]);
    expect(fresh).toHaveLength(2);
    expect(duplicates).toEqual([]);
  });
  it("dedupes within one batch, not only against the row", () => {
    const { fresh, duplicates } = splitNew([], [
      card("a", "notes.md", "notes.md\none"),
      card("b", "notes.md", "notes.md\none"),
    ]);
    expect(fresh).toHaveLength(1);
    expect(duplicates).toHaveLength(1);
  });
  it("the message names one file in the singular", () => {
    expect(duplicateMessage([card("a", "shot.png", "v", "image")])).toBe("shot.png is already attached.");
  });
  it("the message names several files in the plural", () => {
    const duplicates = [card("a", "shot.png", "v", "image"), card("b", "notes.md", "v")];
    expect(duplicateMessage(duplicates)).toBe("shot.png, notes.md are already attached.");
  });
});
