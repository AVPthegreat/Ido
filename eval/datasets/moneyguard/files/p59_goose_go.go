package migrations

import (
	"database/sql"

	"github.com/pressly/goose/v3"
)

func init() {
	goose.AddMigration(upDropCharges, nil)
}

func upDropCharges(tx *sql.Tx) error {
	_, err := tx.Exec("DROP TABLE charges")
	return err
}
