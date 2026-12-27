import { sqliteTable, integer, text } from "drizzle-orm/sqlite-core";

// One bounded record in a new private Space. Never migrate a production database.
export const lab = sqliteTable("ruri_lab_v1", {
  id: integer("id").primaryKey(),
  revision: integer("revision").notNull(),
  body: text("body").notNull(),
});
