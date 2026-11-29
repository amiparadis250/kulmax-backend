"""Start the API for local development: `python run.py`.

Same as `python tasks.py dev`. Docs at http://localhost:8000/docs
"""

import uvicorn

if __name__ == "__main__":
    uvicorn.run("app.main:app", host="127.0.0.1", port=8000, reload=True)
