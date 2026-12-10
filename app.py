"""
CivicSync — Intelligence for Better Cities
WSGI entrypoint for Gunicorn and Flask CLI (`gunicorn -c gunicorn.conf.py app:app`).
"""

from dotenv import load_dotenv

load_dotenv()

from civicsync import create_app  # noqa: E402

app = create_app()

if __name__ == "__main__":
    app.run(debug=True)
