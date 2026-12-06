class ArchiveInvoices < ActiveRecord::Migration[7.1]
  def up
    down
  end

  def down
    drop_table :invoices
  end
end
