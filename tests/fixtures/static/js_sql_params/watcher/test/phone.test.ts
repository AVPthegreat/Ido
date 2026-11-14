import Database from "better-sqlite3";
const db = new Database("x.db");
export function addEvent(sandbox: string, a: string, b: string) {
  db.prepare("INSERT INTO events VALUES (1, 'exam portal', 'k', 'sandbox', ?, 'sandbox-write', ?, ?)").run(`local:${sandbox}`, a, b);
  const stmt = db.prepare("SELECT * FROM events WHERE id = ?");
  return stmt.get(`id:${a}`);
}
export function bad(name: string) {
  return db.query(`SELECT * FROM users WHERE name = '${name}'`);
}
export function badPrepare(name: string) {
  return db.prepare(`SELECT * FROM users WHERE name = '${name}'`).get();
}
