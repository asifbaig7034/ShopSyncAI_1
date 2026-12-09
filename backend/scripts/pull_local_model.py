"""Retired download command; models are now served exclusively by Groq."""


def main(*args,**kwargs):
    raise SystemExit('Local model downloads are retired. Configure Groq in backend/.env.')

if __name__=='__main__':main()
