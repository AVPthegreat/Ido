package wallet

import "database/sql"

func Debit(db *sql.DB, userID int64, amount int64) error {
	var w Wallet
	row := db.QueryRow("SELECT id, balance FROM wallets WHERE user_id = $1", userID)
	if err := row.Scan(&w.ID, &w.Balance); err != nil {
		return err
	}
	w.Balance -= amount
	_, err := db.Exec("UPDATE wallets SET balance = $1 WHERE id = $2", w.Balance, w.ID)
	return err
}
