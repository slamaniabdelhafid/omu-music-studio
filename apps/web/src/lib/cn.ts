/**
 * Class-name merging that knows OMU's type scale (D-134). Imported everywhere as `"cn"`: the
 * tsconfig and vitest aliases point that name here. Without this, the merger (the `cn` package,
 * tailwind-merge compatible) would take `text-small` or `text-ui` for a colour and drop the
 * colour beside it: a primary button lost its black label and showed white on white.
 */
import { createCn } from "cn/config";

export const cn = createCn({
  extend: { classGroups: { "font-size": [{ text: ["display", "title", "heading", "body", "ui", "small", "caption", "micro"] }] } },
});
