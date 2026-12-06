class RemoveLegacyBalanceFromUsers < ActiveRecord::Migration[7.1]
  def change
    remove_column :users, :legacy_balance, :decimal, precision: 12, scale: 2
  end
end
