from test_client_go import journey
import os,sys
if os.getenv('GO_TERM_LLM'):journey(os.environ['GO_TERM_LLM'],sys.argv[1])
