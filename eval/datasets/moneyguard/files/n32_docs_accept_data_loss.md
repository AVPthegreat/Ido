# Database changes

Never run `prisma db push --accept-data-loss` against production: it drops
columns and tables without asking. Use `prisma migrate deploy` in CI.
