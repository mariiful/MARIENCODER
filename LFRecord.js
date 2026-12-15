import { DatabaseSync } from "node:sqlite";

const db = new DatabaseSync(
    new URL("./LFRecord.db", import.meta.url),
    { readOnly: true }
);

export async function searchByNameAndState(name, stateCode) {
    return db.prepare(`
        SELECT * FROM LFRecord
        WHERE cityNm LIKE ? AND stCd = ?
    `).all(`%${name}%`, stateCode).map(row => ({ ...row }));
}

export async function searchByObs(obs) {
    const query = obs.length <= 4
        ? "SELECT * FROM LFRecord WHERE obsStn = ?"
        : "SELECT * FROM LFRecord WHERE primTecci = ?";

    const row = db.prepare(query).get(obs);
    return row ? { ...row } : null;
}

export async function searchByCoopId(coopId) {
    const row = db.prepare(`
        SELECT * FROM LFRecord WHERE coopId = ?
    `).get(coopId);

    return row ? { ...row } : null;
}

export async function getTableSchema() {
    return db.prepare("PRAGMA table_info(LFRecord)")
        .all()
        .map(row => row.name);
}