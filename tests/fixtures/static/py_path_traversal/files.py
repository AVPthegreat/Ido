import os

from flask import Flask, request

app = Flask(__name__)
BASE_DIR = "/srv/uploads"


@app.route("/download")
def download():
    filename = request.args.get("file", "")
    path = os.path.join(BASE_DIR, filename)
    with open(path, "rb") as fh:
        return fh.read()


@app.route("/hello")
def hello():
    who = request.args.get("who", "world")
    return "<h1>Hello " + who + "</h1>"
