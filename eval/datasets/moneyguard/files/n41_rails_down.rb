class AddInvoiceNotes < ActiveRecord::Migration[7.1]
  def up
    create_table :invoice_notes do |t|
      t.text :body
    end
  end

  def down
    drop_table :invoice_notes
  end
end
