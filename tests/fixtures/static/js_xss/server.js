const express = require("express");
const mysql = require("mysql");

const app = express();
const db = mysql.createConnection({ host: "localhost", user: "app" });

app.get("/greet", (req, res) => {
  const name = req.query.name;
  res.send("<p>Hello " + name + "</p>");
});

app.get("/item", (req, res) => {
  db.query("SELECT * FROM items WHERE id = " + req.query.id, (err, rows) => {
    res.json(rows);
  });
});

app.listen(3000);
