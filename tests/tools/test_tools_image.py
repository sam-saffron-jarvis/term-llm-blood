"""Real image subcommand, fake delegated endpoint. Never request a paid image."""
from chat_driver import Chat
from image_driver import Image, PNG
from test_tools_profiles import call, approve, finish

with Image() as proxy:
    image=call('image_generate',{'prompt':'Draw a pear','output_path':'fruit.png'})
    with Chat(args=('--tools','image_generate'),config_suffix=proxy.config.read_text(),turns=[image,['All done']]) as s:
        dest=s.root/'fruit.png'
        s.send('Draw fruit\r')
        s.expect('Allow image_generate?')
        s.expect('y/n')
        assert not proxy.posts and not dest.exists()
        s.send('y')
        finish(s)
        result=s.requests[-1]['messages'][-1]['content']
        assert dest.exists(),(result,proxy.gets,proxy.paths)
        assert dest.read_bytes()==PNG and len(proxy.posts)==1 and proxy.posts[0]['prompt']=='Draw a pear'
print('OK: approved image generated once via local proxy and saved as PNG')
